"""
Tests for the dream pass's skill-schema routing (H-01/F-12).

Why: the dream pass previously hardcoded `SET search_path TO stig` and
used the `forge_admin` role, so every non-STIG run credit-assigned
against the wrong Postgres schema. It now routes through the pooled
per-skill role (`forge_<schema>`), whose search_path is pinned at
bootstrap. These tests guard the static wiring — schema normalization,
schema→dir resolution, and the `skill` parameters — without needing a
live DB or a completed run (the full behavioral acceptance needs a live
CVE run: VM + Vuls + Postgres + Neo4j).
"""

import inspect

from gemma_forge.dream.pass_ import (
    _attach_fix_scripts,
    _resolve_jsonl_path,
    _schema_of,
    compute_category_credits,
    rebuild_lessons_projection,
    run_dream_pass,
)
from gemma_forge.skills.loader import find_skill_dir_by_schema


class TestSchemaNormalization:
    def test_short_form_is_identity(self):
        assert _schema_of("stig") == "stig"
        assert _schema_of("cve") == "cve"

    def test_full_dir_name_normalizes_to_schema(self):
        assert _schema_of("stig-rhel9") == "stig"
        assert _schema_of("cve-response") == "cve"

    def test_pentest_style_single_segment(self):
        # network-pentest's schema is declared as "pentest"; a bare dir
        # name still normalizes to its first hyphen segment.
        assert _schema_of("network-pentest") == "network"


class TestSchemaToDirResolution:
    """The dream pass resolves schema→skill-dir via each manifest's declared
    schema (find_skill_dir_by_schema), not a hardcoded {stig:..., cve:...} map."""

    def test_stig_schema_resolves(self):
        d = find_skill_dir_by_schema("stig")
        assert d is not None and d.name == "stig-rhel9"

    def test_cve_schema_resolves(self):
        d = find_skill_dir_by_schema("cve")
        assert d is not None and d.name == "cve-response"

    def test_unknown_schema_returns_none(self):
        assert find_skill_dir_by_schema("no-such-schema-xyz") is None


class TestDreamPassAcceptsSkill:
    """The functions that previously hardcoded the stig schema now take a
    `skill` argument so they operate on the running skill's schema."""

    def test_compute_category_credits_takes_skill(self):
        assert "skill" in inspect.signature(compute_category_credits).parameters

    def test_rebuild_lessons_projection_takes_skill(self):
        assert "skill" in inspect.signature(rebuild_lessons_projection).parameters

    def test_resolve_jsonl_path_takes_skill(self):
        assert "skill" in inspect.signature(_resolve_jsonl_path).parameters

    def test_run_dream_pass_still_takes_skill(self):
        assert "skill" in inspect.signature(run_dream_pass).parameters


class TestAttachFixScripts:
    """`_attach_fix_scripts` maps each retrieval to the fix_script that ran in
    the same (rule_id, attempt_num, tip_id) — H-06/F-16. When
    tip_retrievals.attempt_id is populated (attempt_num carried via the join),
    it must attribute to the EXACT attempt even if a Worker prompt carried a
    number of tips != K (5). Positional idx//K bucketing is the fallback for
    legacy rows where attempt_id (and thus attempt_num) is NULL."""

    def test_exact_attribution_when_attempt_num_present(self):
        # A rule whose attempt 1 carried 3 tips and attempt 2 carried 2 tips.
        # Positional idx//5 bucketing would put ALL 5 in attempt 1 (wrong);
        # the join-supplied attempt_num must attribute correctly.
        retrievals = [
            {"id": 1, "tip_id": 10, "rule_id": "R", "retrieved_at": 1, "attempt_num": 1},
            {"id": 2, "tip_id": 11, "rule_id": "R", "retrieved_at": 2, "attempt_num": 1},
            {"id": 3, "tip_id": 12, "rule_id": "R", "retrieved_at": 3, "attempt_num": 1},
            {"id": 4, "tip_id": 20, "rule_id": "R", "retrieved_at": 4, "attempt_num": 2},
            {"id": 5, "tip_id": 21, "rule_id": "R", "retrieved_at": 5, "attempt_num": 2},
        ]
        script_map = {
            ("R", 1, 10): "script_A1",
            ("R", 1, 11): "script_A1",
            ("R", 1, 12): "script_A1",
            ("R", 2, 20): "script_A2",
            ("R", 2, 21): "script_A2",
        }
        out = {r["id"]: r["fix_script"] for r in _attach_fix_scripts(retrievals, script_map)}
        assert out == {
            1: "script_A1",
            2: "script_A1",
            3: "script_A1",
            4: "script_A2",
            5: "script_A2",
        }

    def test_positional_fallback_when_attempt_num_null(self):
        # Legacy rows: attempt_num is None, so idx//K (K=5) buckets by order.
        retrievals = [
            {"id": i, "tip_id": 100 + i, "rule_id": "R", "retrieved_at": i, "attempt_num": None}
            for i in range(1, 8)  # 7 rows -> attempt 1 (first 5), attempt 2 (next 2)
        ]
        script_map = {("R", 1, 100 + i): "A1" for i in range(1, 6)}
        script_map.update({("R", 2, 100 + i): "A2" for i in range(6, 8)})
        out = {r["id"]: r["fix_script"] for r in _attach_fix_scripts(retrievals, script_map)}
        assert out == {1: "A1", 2: "A1", 3: "A1", 4: "A1", 5: "A1", 6: "A2", 7: "A2"}
