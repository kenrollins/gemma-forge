"""The "clutch" — a per-category difficulty model.

The clutch learns how hard each work-item category is from prior runs
(via the MemoryStore protocol) and exposes that as a read-only summary:
per-category success rates, average attempts, and a recommended
concurrency *label* for the dashboard.

Historically the clutch was meant to be a live adaptive concurrency
controller — engage more parallel workers on easy categories, disengage
to serial on hard ones (the automotive metaphor: a clutch transfers power
from the engine/GPU to the wheels/workers only when the road is smooth).
That scheduling surface has been removed: the v5 harness runs strictly
SERIAL, so nothing consumed the batch-selection or worker-recommendation
methods. What remains is the difficulty model and its snapshot, which the
harness emits as ``clutch_initialized`` telemetry.

The clutch is skill-agnostic — it operates on CategoryStats from the
MemoryStore.
"""

import logging
from dataclasses import dataclass, field

from gemma_forge.harness.memory_store import CategoryStats, MemoryStoreProtocol

logger = logging.getLogger(__name__)


@dataclass
class ClutchConfig:
    """Configuration for the adaptive concurrency controller."""

    max_workers: int = 3  # hard ceiling
    min_workers: int = 1  # always at least one
    # Category thresholds for concurrency decisions
    easy_threshold: float = 0.85  # success_rate above this → full parallel
    hard_threshold: float = 0.50  # success_rate below this → serial only
    # First run (no data) defaults to serial
    default_workers_no_data: int = 1


@dataclass
class ClutchState:
    """Current clutch state — readable by the dashboard."""

    recommended_workers: int = 1
    reason: str = "no prior data"
    category_decisions: dict = field(default_factory=dict)
    has_prior_data: bool = False


class Clutch:
    """Per-category difficulty model (NOT a live scheduler).

    Reads CategoryStats from the MemoryStore and summarizes, per category,
    how well prior runs did (success rate, average attempts) plus a
    concurrency *label* for the dashboard. It does not select batches or
    drive parallel execution — the v5 harness runs strictly serial and
    parallel execution is not wired.

    Usage:
        clutch = Clutch(config, mem_store)
        clutch.initialize()  # loads the difficulty model from prior runs
        clutch.snapshot()    # difficulty summary for telemetry / dashboard
    """

    def __init__(
        self,
        config: ClutchConfig | None = None,
        mem_store: MemoryStoreProtocol | None = None,
    ):
        self.config = config or ClutchConfig()
        self.mem_store = mem_store
        self.state = ClutchState()
        self._category_stats: dict[str, CategoryStats] = {}

    def initialize(self) -> None:
        """Load difficulty model from prior runs."""
        if self.mem_store is None:
            self.state.reason = "no memory store"
            return

        stats = self.mem_store.get_category_stats()
        if not stats:
            self.state.reason = "first run — no prior data, starting serial"
            return

        self.state.has_prior_data = True
        for cs in stats:
            self._category_stats[cs.category] = cs

        # Compute overall recommendation
        avg_success = sum(cs.success_rate for cs in stats) / len(stats)
        if avg_success >= self.config.easy_threshold:
            self.state.recommended_workers = self.config.max_workers
            self.state.reason = f"prior data: {avg_success:.0%} avg success → max parallel"
        elif avg_success >= self.config.hard_threshold:
            self.state.recommended_workers = 2
            self.state.reason = f"prior data: {avg_success:.0%} avg success → moderate parallel"
        else:
            self.state.recommended_workers = 1
            self.state.reason = f"prior data: {avg_success:.0%} avg success → serial"

        # Per-category decisions
        for cs in stats:
            if cs.success_rate >= self.config.easy_threshold:
                decision = self.config.max_workers
                label = "easy"
            elif cs.success_rate >= self.config.hard_threshold:
                decision = 2
                label = "moderate"
            else:
                decision = 1
                label = "hard"
            self.state.category_decisions[cs.category] = {
                "workers": decision,
                "label": label,
                "success_rate": round(cs.success_rate, 2),
                "avg_attempts": round(cs.avg_attempts, 1),
                "total_items": cs.total_items,
            }

        logger.info("Clutch initialized: %d categories from prior runs", len(self._category_stats))
        for cat, dec in self.state.category_decisions.items():
            logger.info(
                "  %s: %s (%.0f%% success, %.1f avg attempts) → %d workers",
                cat,
                dec["label"],
                dec["success_rate"] * 100,
                dec["avg_attempts"],
                dec["workers"],
            )

    def snapshot(self) -> dict:
        """State snapshot for event logging / dashboard."""
        return {
            "recommended_workers": self.state.recommended_workers,
            "reason": self.state.reason,
            "has_prior_data": self.state.has_prior_data,
            "category_decisions": self.state.category_decisions,
        }
