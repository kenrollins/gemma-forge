"""Persistent cross-run memory store — Postgres backend.

The MemoryStore persists decision traces, strategic lessons, and
difficulty estimates across runs. Phase C3 of the memory refactor
(ADR-0016) replaced the prior SQLite implementation with a Postgres-
backed one running against the shared Supabase Postgres on the host
(database ``gemma_forge``, schema named after the skill).

Schema (one per skill, in ``<skill>.*`` — e.g. ``stig.*``, ``cve.*``):
  runs             — one row per harness execution
  work_items       — outcomes per work item per run
  attempts         — decision traces: approach, evaluation, reflection
  lessons_current  — cross-run lessons (legacy ``weight``; the dream
                     pass writes ``confidence`` separately)

Design: the harness interacts through ``MemoryStoreProtocol``. This
module provides the Postgres implementation. The Reflective tier
(Neo4j + Graphiti) is the source of truth for lessons; the Postgres
``lessons_current`` table is a fast read-side projection rebuilt by
the dream pass between runs.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from psycopg_pool import ConnectionPool

from gemma_forge.harness.db import get_pool

logger = logging.getLogger(__name__)


# -- Data types --------------------------------------------------------------


@dataclass
class StoredLesson:
    """A strategic lesson learned from one or more runs."""

    id: int = 0
    category: str = ""
    lesson: str = ""
    source_run_id: str = ""
    source_item_id: str = ""
    success_count: int = 0
    failure_count: int = 0
    weight: float = 0.5  # frequency-driven; the dream pass adds confidence separately
    confidence: float | None = None  # dream-pass output, in [-1, +1]; NULL pre-dream

    @property
    def composite_score(self) -> float:
        """Ranking score used by load_lessons / load_all_lessons.

        Mirrors the SQL ``weight * COALESCE((confidence + 1.0)/2.0, 0.5)``.
        Surfaced on the dataclass so ``prompt_assembled`` events can record
        the exact rank a lesson held when it was retrieved — the auditability
        gap that Run 4's wins-decomposition diagnostic had to reconstruct
        by hand (see docs/drafts/run4-architectural-analysis.md §"Update
        2026-04-16 (evening)").
        """
        conf_mult = 0.5 if self.confidence is None else (self.confidence + 1.0) / 2.0
        return self.weight * conf_mult


@dataclass
class StoredAttempt:
    """A single attempt trace from a prior run."""

    run_id: str = ""
    item_id: str = ""
    attempt_num: int = 0
    approach: str = ""
    eval_passed: bool = False
    failure_mode: str = ""
    reflection: str = ""
    lesson: str = ""
    banned_pattern: str = ""
    wall_time_s: float = 0.0


@dataclass
class CategoryStats:
    """Aggregated performance stats for a category — feeds the clutch."""

    category: str = ""
    total_items: int = 0
    completed: int = 0
    escalated: int = 0
    success_rate: float = 0.0
    avg_attempts: float = 0.0
    avg_wall_time_s: float = 0.0
    total_runs_seen: int = 0


# -- Protocol ----------------------------------------------------------------


@runtime_checkable
class MemoryStoreProtocol(Protocol):
    """Abstract memory persistence — Postgres-backed in production,
    pluggable for tests and future backends."""

    def initialize(self) -> None: ...
    def start_run(self, skill_name: str, config: dict) -> str: ...
    def end_run(self, run_id: str, summary: dict) -> None: ...

    def save_item_outcome(
        self,
        run_id: str,
        item_id: str,
        title: str,
        category: str,
        outcome: str,
        attempts: int,
        wall_time_s: float,
    ) -> None: ...

    def save_attempt(
        self,
        run_id: str,
        item_id: str,
        attempt_num: int,
        approach: str,
        eval_passed: bool,
        failure_mode: str,
        reflection: str,
        lesson: str,
        banned_pattern: str,
        wall_time_s: float,
    ) -> int | None: ...

    def save_lesson(self, category: str, lesson: str, run_id: str, item_id: str) -> None: ...
    def update_lesson_weight(self, lesson_id: int, success: bool) -> None: ...

    def load_lessons(
        self, category: str, min_weight: float = 0.0, limit: int = 10
    ) -> list[StoredLesson]: ...
    def load_global_bans(self) -> list[str]: ...
    def query_prior_attempts(self, item_id: str, limit: int = 10) -> list[StoredAttempt]: ...
    def get_category_stats(self) -> list[CategoryStats]: ...
    def get_run_count(self) -> int: ...


# -- Postgres implementation -------------------------------------------------


class PostgresMemoryStore:
    """Postgres-backed memory store, scoped to one skill schema.

    Reuses the process-wide connection pool from ``gemma_forge.harness.db``.
    The pool's role (``forge_<skill>``) has its ``search_path`` pinned at
    bootstrap time so unqualified table names resolve into the skill schema.
    """

    def __init__(self, skill: str = "stig", *, pool: ConnectionPool | None = None):
        self.skill = skill
        self._role = f"forge_{skill}"
        self._pool: ConnectionPool | None = pool

    # -- Lifecycle -----------------------------------------------------------

    def initialize(self) -> None:
        """Open / verify the connection pool. Schema is applied separately
        by ``tools/apply_migrations.sh``; this method only proves we can talk."""
        if self._pool is None:
            self._pool = get_pool(self._role)
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT current_user, current_database(), current_setting('search_path')")
            row = cur.fetchone()
            if row is None:
                raise RuntimeError("memory store connectivity probe returned no row")
            user, db, path = row
        logger.info(
            "Memory store ready: user=%s db=%s search_path=%s skill=%s",
            user,
            db,
            path,
            self.skill,
        )

    def close(self) -> None:
        """Pool lifetime is process-wide; nothing to close per-store."""
        self._pool = None

    def _conn(self):
        if self._pool is None:
            self.initialize()
        assert self._pool is not None  # initialize() sets it
        return self._pool.connection()

    # -- Run lifecycle -------------------------------------------------------

    def start_run(self, skill_name: str, config: dict) -> str:
        run_id = str(uuid.uuid4())[:12]
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO runs (id, skill, started_at, config) "
                    "VALUES (%s, %s, to_timestamp(%s), %s::jsonb)",
                    (run_id, skill_name, time.time(), json.dumps(config)),
                )
            conn.commit()
        logger.info("Memory store: run %s started (skill=%s)", run_id, skill_name)
        return run_id

    def end_run(self, run_id: str, summary: dict) -> None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE runs SET ended_at = to_timestamp(%s), summary = %s::jsonb WHERE id = %s",
                    (time.time(), json.dumps(summary), run_id),
                )
            conn.commit()

    # -- Item outcomes -------------------------------------------------------

    def save_item_outcome(
        self,
        run_id: str,
        item_id: str,
        title: str,
        category: str,
        outcome: str,
        attempts: int,
        wall_time_s: float,
    ) -> None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO work_items
                        (run_id, item_id, title, category, outcome, attempts, wall_time_s)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (run_id, item_id) DO UPDATE SET
                        title = EXCLUDED.title,
                        category = EXCLUDED.category,
                        outcome = EXCLUDED.outcome,
                        attempts = EXCLUDED.attempts,
                        wall_time_s = EXCLUDED.wall_time_s
                    """,
                    (run_id, item_id, title, category, outcome, attempts, wall_time_s),
                )
            conn.commit()

    # -- Attempt traces ------------------------------------------------------

    # Sentinel item_id used by ralph.py's end-of-run ban persistence
    # (legacy SQLite pattern: bans were stored as pseudo-attempts on
    # a fake work item). The new schema has a (run_id, item_id) FK on
    # attempts -> work_items, so we route these writes to the dedicated
    # bans table instead. ralph.py keeps its single save_attempt call.
    _BAN_SENTINEL = "_global_ban"

    def save_attempt(
        self,
        run_id: str,
        item_id: str,
        attempt_num: int,
        approach: str,
        eval_passed: bool,
        failure_mode: str,
        reflection: str,
        lesson: str,
        banned_pattern: str,
        wall_time_s: float,
    ) -> int | None:
        """Persist an attempt trace. Returns the new attempts.id, or
        None for ban-sentinel writes (which go to the bans table instead).

        The returned id is used by ralph.py to backfill
        tip_retrievals.attempt_id, which was previously hardcoded to
        NULL — see DEF-27 / journey/38.5 for why per-retrieval ↔ per-attempt
        linkage matters.
        """
        if item_id == self._BAN_SENTINEL:
            self._save_ban(run_id, banned_pattern)
            return None
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO attempts
                        (run_id, item_id, attempt_num, approach, eval_passed,
                         failure_mode, reflection, lesson, banned_pattern,
                         wall_time_s, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                    RETURNING id
                    """,
                    (
                        run_id,
                        item_id,
                        attempt_num,
                        approach[:500],
                        bool(eval_passed),
                        failure_mode,
                        reflection[:500],
                        lesson[:200],
                        banned_pattern[:200],
                        wall_time_s,
                    ),
                )
                new_id = cur.fetchone()[0]
            conn.commit()
        return new_id

    def _save_ban(self, run_id: str, pattern: str) -> None:
        """Upsert a banned pattern for this run. Empty patterns ignored."""
        if not pattern:
            return
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO bans (run_id, pattern)
                    VALUES (%s, %s)
                    ON CONFLICT (run_id, pattern) DO NOTHING
                    """,
                    (run_id, pattern[:200]),
                )
            conn.commit()

    # -- Lessons (cross-run meta-cognitions) ---------------------------------

    def save_lesson(self, category: str, lesson: str, run_id: str, item_id: str) -> None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                # Deduplicate on (category, exact lesson text). Repeated lessons
                # boost the legacy frequency weight; the dream pass owns confidence.
                cur.execute(
                    "SELECT id FROM lessons_current WHERE category = %s AND lesson = %s",
                    (category, lesson),
                )
                row = cur.fetchone()
                if row is not None:
                    cur.execute(
                        "UPDATE lessons_current SET "
                        "    weight = LEAST(weight + 0.1, 1.0), "
                        "    success_count = success_count + 1, "
                        "    updated_at = now() "
                        "WHERE id = %s",
                        (row[0],),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO lessons_current
                            (category, lesson, source_run_id, source_item_id, weight)
                        VALUES (%s, %s, %s, %s, 0.5)
                        """,
                        (category, lesson, run_id, item_id),
                    )
            conn.commit()

    def update_lesson_weight(self, lesson_id: int, success: bool) -> None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                if success:
                    cur.execute(
                        "UPDATE lessons_current SET "
                        "    weight = LEAST(weight + 0.1, 1.0), "
                        "    success_count = success_count + 1, "
                        "    updated_at = now() "
                        "WHERE id = %s",
                        (lesson_id,),
                    )
                else:
                    cur.execute(
                        "UPDATE lessons_current SET "
                        "    weight = GREATEST(weight - 0.05, 0.0), "
                        "    failure_count = failure_count + 1, "
                        "    updated_at = now() "
                        "WHERE id = %s",
                        (lesson_id,),
                    )
            conn.commit()

    # -- Read path -----------------------------------------------------------

    def load_lessons(
        self, category: str, min_weight: float = 0.0, limit: int = 10
    ) -> list[StoredLesson]:
        with self._conn() as conn, conn.cursor() as cur:
            # Composite ranking: weight × confidence_multiplier.
            # confidence [-1,+1] maps to multiplier [0,1] via (conf+1)/2.
            # NULL confidence (pre-dream-pass lessons) treated as neutral (0.5×).
            # A lesson with weight=1.0 and confidence=-1.0 scores 0.0;
            # a lesson with weight=0.5 and confidence=+1.0 scores 0.5.
            cur.execute(
                """
                    SELECT id, category, lesson, source_run_id, source_item_id,
                           success_count, failure_count, weight, confidence
                    FROM lessons_current
                    WHERE category = %s AND weight >= %s
                    ORDER BY weight * COALESCE((confidence + 1.0) / 2.0, 0.5) DESC, id
                    LIMIT %s
                    """,
                (category, min_weight, limit),
            )
            rows = cur.fetchall()
        return [
            StoredLesson(
                id=r[0],
                category=r[1],
                lesson=r[2],
                source_run_id=r[3] or "",
                source_item_id=r[4] or "",
                success_count=r[5] or 0,
                failure_count=r[6] or 0,
                weight=float(r[7]) if r[7] is not None else 0.0,
                confidence=float(r[8]) if r[8] is not None else None,
            )
            for r in rows
        ]

    def load_all_lessons(self, min_weight: float = 0.2, limit: int = 30) -> list[StoredLesson]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                    SELECT id, category, lesson, source_run_id, source_item_id,
                           success_count, failure_count, weight, confidence
                    FROM lessons_current
                    WHERE weight >= %s
                    ORDER BY weight * COALESCE((confidence + 1.0) / 2.0, 0.5) DESC, id
                    LIMIT %s
                    """,
                (min_weight, limit),
            )
            rows = cur.fetchall()
        return [
            StoredLesson(
                id=r[0],
                category=r[1],
                lesson=r[2],
                source_run_id=r[3] or "",
                source_item_id=r[4] or "",
                success_count=r[5] or 0,
                failure_count=r[6] or 0,
                weight=float(r[7]) if r[7] is not None else 0.0,
                confidence=float(r[8]) if r[8] is not None else None,
            )
            for r in rows
        ]

    def load_global_bans(self) -> list[str]:
        """Distinct banned patterns across all runs.

        Reads from the dedicated bans table (where ralph.py routes its
        end-of-run ban persistence via the _global_ban sentinel) plus
        any banned_pattern carried on real attempts (legacy field that
        the harness no longer fills, but the migrated SQLite history
        had it on a few rows).
        """
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                    SELECT pattern FROM (
                        SELECT pattern FROM bans
                        UNION
                        SELECT banned_pattern AS pattern FROM attempts
                          WHERE banned_pattern IS NOT NULL
                            AND banned_pattern <> ''
                    ) AS u
                    ORDER BY pattern
                    LIMIT 200
                    """
            )
            rows = cur.fetchall()
        return [r[0] for r in rows]

    def query_prior_attempts(self, item_id: str, limit: int = 10) -> list[StoredAttempt]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                    SELECT run_id, item_id, attempt_num, approach, eval_passed,
                           failure_mode, reflection, lesson, banned_pattern, wall_time_s
                    FROM attempts
                    WHERE item_id = %s
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                (item_id, limit),
            )
            rows = cur.fetchall()
        return [
            StoredAttempt(
                run_id=r[0],
                item_id=r[1],
                attempt_num=r[2],
                approach=r[3] or "",
                eval_passed=bool(r[4]),
                failure_mode=r[5] or "",
                reflection=r[6] or "",
                lesson=r[7] or "",
                banned_pattern=r[8] or "",
                wall_time_s=float(r[9]) if r[9] is not None else 0.0,
            )
            for r in rows
        ]

    # -- Difficulty model (for the clutch) -----------------------------------

    def get_category_stats(self) -> list[CategoryStats]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    category,
                    COUNT(*)::int                                                AS total,
                    SUM(CASE WHEN outcome = 'completed' THEN 1 ELSE 0 END)::int  AS completed,
                    SUM(CASE WHEN outcome = 'escalated' THEN 1 ELSE 0 END)::int  AS escalated,
                    AVG(CASE WHEN outcome = 'completed' THEN 1.0 ELSE 0.0 END)   AS success_rate,
                    AVG(attempts)                                                 AS avg_attempts,
                    AVG(wall_time_s)                                              AS avg_time,
                    COUNT(DISTINCT run_id)::int                                   AS runs_seen
                FROM work_items
                WHERE outcome IN ('completed', 'escalated')
                GROUP BY category
                ORDER BY success_rate DESC NULLS LAST
                """
            )
            rows = cur.fetchall()
        return [
            CategoryStats(
                category=r[0],
                total_items=r[1],
                completed=r[2],
                escalated=r[3],
                success_rate=float(r[4]) if r[4] is not None else 0.0,
                avg_attempts=float(r[5]) if r[5] is not None else 0.0,
                avg_wall_time_s=float(r[6]) if r[6] is not None else 0.0,
                total_runs_seen=r[7],
            )
            for r in rows
        ]

    def get_run_count(self) -> int:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM runs")
            row = cur.fetchone()
        return int(row[0]) if row else 0

    # -- Summary -------------------------------------------------------------

    def summary(self) -> str:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM runs")
            runs = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM work_items")
            items = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM attempts")
            attempts = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM lessons_current")
            lessons = cur.fetchone()[0]
        return (
            f"Memory store (skill={self.skill}): "
            f"{runs} runs, {items} items, {attempts} attempts, {lessons} lessons"
        )
