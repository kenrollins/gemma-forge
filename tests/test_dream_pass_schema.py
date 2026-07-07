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
