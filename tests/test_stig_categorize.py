"""
Tests for the STIG skill's rule categorizer.

Why here (not in test_harness_helpers): rule categorization is a
SKILL concern, not a harness property. `_categorize_rule` lives in
`skills/stig-rhel9/runtime.py` — the harness no longer classifies SCAP
rule-id shapes (H-08/F-06 removed the STIG-specific `categorize_rule`
from ralph.py). These property tests moved with the function.

The skill runtime is loaded the same way the harness loads it (and the
way test_v4_interfaces.py does): importlib from the skill directory.
"""

# Note: do NOT add `from __future__ import annotations` — the STIG runtime
# module's ADK tool parsing requires real type objects, matching ralph.py.
import importlib.util
from pathlib import Path

import pytest

from gemma_forge.skills.loader import load_skill

_RUNTIME_PATH = Path(__file__).parent.parent / "skills" / "stig-rhel9" / "runtime.py"


def _load_categorize_rule():
    spec = importlib.util.spec_from_file_location("stig_runtime_for_categorize", _RUNTIME_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._categorize_rule


categorize_rule = _load_categorize_rule()


# =============================================================================
# Property: _categorize_rule covers known categories
# =============================================================================


class TestCategorizeRule:
    def test_property_aide_rules_are_integrity_monitoring(self):
        assert (
            categorize_rule("xccdf_org.ssgproject.content_rule_aide_build_database")
            == "integrity-monitoring"
        )
        assert (
            categorize_rule("xccdf_org.ssgproject.content_rule_package_aide_installed")
            == "integrity-monitoring"
        )
        assert (
            categorize_rule("xccdf_org.ssgproject.content_rule_aide_check_audit_tools")
            == "integrity-monitoring"
        )

    def test_property_sudo_rules_are_privileged_access(self):
        assert (
            categorize_rule("xccdf_org.ssgproject.content_rule_sudo_remove_nopasswd")
            == "privileged-access"
        )
        assert (
            categorize_rule("xccdf_org.ssgproject.content_rule_sudoers_validate_passwd")
            == "privileged-access"
        )

    def test_property_unknown_rules_classify_as_other(self):
        assert (
            categorize_rule("xccdf_org.ssgproject.content_rule_completely_made_up_xyz") == "other"
        )
        assert categorize_rule("") == "other"

    def test_property_categorization_is_deterministic(self):
        rid = "xccdf_org.ssgproject.content_rule_partition_for_var_log_audit"
        results = [categorize_rule(rid) for _ in range(10)]
        assert len(set(results)) == 1

    def test_property_partition_rules_classify_as_filesystem(self):
        assert (
            categorize_rule("xccdf_org.ssgproject.content_rule_partition_for_var_log_audit")
            == "filesystem"
        )
        assert (
            categorize_rule("xccdf_org.ssgproject.content_rule_mount_option_home_nodev")
            == "filesystem"
        )

    def test_property_fips_rules_classify_as_cryptography(self):
        assert (
            categorize_rule("xccdf_org.ssgproject.content_rule_enable_fips_mode") == "cryptography"
        )
        # "aide" appears first in the check order, so aide_use_fips_hashes
        # gets "integrity-monitoring". Documented behavior — order matters.
        assert categorize_rule("xccdf_org.ssgproject.content_rule_aide_use_fips_hashes") in (
            "cryptography",
            "integrity-monitoring",
        )


# =============================================================================
# Property: safety bans are skill-declared, not harness-hardcoded (H-08/F-06)
# =============================================================================


_EXPECTED_SAFETY_BANS = {
    r"\bsystemctl\s+(stop|disable)\s+sshd",
    r"\bsystemctl\s+(stop|disable)\s+firewalld",
    r"\breboot\b",
    r"\bshutdown\b",
    r"\binit\s+[06]\b",
}


class TestSkillSafetyBansDeclared:
    """The sshd/firewalld/reboot safety list moved out of the harness
    (SemanticMemory.ALWAYS_BANNED) into the skill manifests. Both host-
    mutating skills must declare it so the harness holds no skill-specific
    policy."""

    def test_stig_declares_safety_bans(self):
        skill = load_skill("stig-rhel9")
        assert set(skill.manifest.safety_bans) == _EXPECTED_SAFETY_BANS

    def test_cve_declares_safety_bans(self):
        skill = load_skill("cve-response")
        assert set(skill.manifest.safety_bans) == _EXPECTED_SAFETY_BANS


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
