"""Unittest runner with process-wide network egress interception and evidence JSON."""
from __future__ import annotations

import argparse
import http.client
import json
import socket
import sys
import unittest
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


class NetworkBlocked(AssertionError):
    pass


BLOCKED_ATTEMPTS = 0
_INSTALLED = False


def _block(*_args, **_kwargs):
    global BLOCKED_ATTEMPTS
    BLOCKED_ATTEMPTS += 1
    raise NetworkBlocked("OFFLINE_NETWORK_EGRESS_BLOCKED")


def install_network_guard() -> None:
    """Block URL clients and the socket layer before importing any test modules."""
    global _INSTALLED
    if _INSTALLED:
        return
    urllib.request.urlopen = _block
    urllib.request.OpenerDirector.open = _block
    socket.create_connection = _block
    socket.getaddrinfo = _block
    socket.socket.connect = _block
    socket.socket.connect_ex = _block
    http.client.HTTPConnection.connect = _block
    http.client.HTTPSConnection.connect = _block
    _INSTALLED = True


install_network_guard()
if __name__ == "__main__":
    # Make test imports resolve to this runner instance, not a second module with a second counter.
    sys.modules["work11f.offline_runner"] = sys.modules[__name__]

REQUIRED_MODULES = (
    "test_foundation", "test_live_provisional", "test_provisional_analytics",
    "test_provisional_pipeline", "test_work11f", "test_work11f_hf01",
    "test_work11f_hf02_diagnostic", "test_work11f_hf03",
    "test_work11f_hf04_paired_rows", "test_work11f_hf05_evidence_audit", "test_work11f_hf06_capture",
)
REQUIRED_TESTS = (
    "test_work11f_hf01.Work11FHF01SchemaTests.test_verified_call_route_slug_is_preserved_as_provider_identifier",
    "test_work11f_hf01.Work11FHF01SchemaTests.test_route_identity_components_must_match_expiration_strike_and_side",
    "test_work11f_hf03.Work11FHF03Tests.test_misconfigured_live_client_is_blocked_by_offline_guard",
    "test_work11f_hf03.Work11FHF03Tests.test_diagnostic_is_durable_before_converter_failure",
    "test_work11f_hf03.Work11FHF03Tests.test_fixture_sanitization_and_source_label",
    "test_work11f_hf03.Work11FHF03Tests.test_fixture_dry_run_writes_nonempty_valid_json_and_survives_failure",
    "test_work11f_hf03.Work11FHF03Tests.test_put_route_slug_is_accepted_only_for_put_and_exact_components",
    "test_work11f_hf04_paired_rows.Work11FHF04PairedRowTests.test_one_source_strike_row_expands_into_distinct_call_and_put",
    "test_work11f_hf04_paired_rows.Work11FHF04PairedRowTests.test_call_route_does_not_masquerade_as_put_identity",
    "test_work11f_hf04_paired_rows.Work11FHF04PairedRowTests.test_null_values_are_not_replaced_with_zero",
    "test_work11f_hf04_paired_rows.Work11FHF04PairedRowTests.test_source_row_retains_both_side_fields_even_when_option_ids_are_null",
    "test_work11f_hf05_evidence_audit.Work11FHF05EvidenceAuditTests.test_live_diagnostic_hash_and_source_are_preserved",
    "test_work11f_hf05_evidence_audit.Work11FHF05EvidenceAuditTests.test_uncaptured_side_fields_remain_not_captured",
    "test_work11f_hf05_evidence_audit.Work11FHF05EvidenceAuditTests.test_synthetic_fixture_is_not_promoted_to_nvda_evidence",
    "test_work11f_hf05_evidence_audit.Work11FHF05EvidenceAuditTests.test_internal_key_is_blocked_until_live_components_verified",
    "test_work11f_hf05_evidence_audit.Work11FHF05EvidenceAuditTests.test_next_capture_is_spec_only_and_hf05_makes_no_request",
    "test_work11f_hf06_capture.Work11FHF06CaptureTests.test_four_metric_state_accounting_distinguishes_absent_null_zero_positive_invalid",
    "test_work11f_hf06_capture.Work11FHF06CaptureTests.test_paired_row_builds_distinct_internal_call_put_ids",
    "test_work11f_hf06_capture.Work11FHF06CaptureTests.test_diagnostic_survives_converter_failure",
)


class RecordingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.executed_ids: list[str] = []

    def startTest(self, test):
        self.executed_ids.append(test.id())
        super().startTest(test)


class RecordingRunner(unittest.TextTestRunner):
    resultclass = RecordingResult


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--tests", type=Path, default=Path("tests"))
    args = parser.parse_args()
    loader = unittest.defaultTestLoader
    suite = loader.discover(str(args.tests), pattern="test*.py")
    all_ids: list[str] = []

    def flatten(test):
        if isinstance(test, unittest.TestSuite):
            for child in test:
                flatten(child)
        else:
            all_ids.append(test.id())
    flatten(suite)
    discovered_modules = sorted({item.split(".")[0] for item in all_ids})
    missing_modules = sorted(set(REQUIRED_MODULES) - set(discovered_modules))
    missing_required = sorted(set(REQUIRED_TESTS) - set(all_ids))
    before = BLOCKED_ATTEMPTS
    result = RecordingRunner(verbosity=2).run(suite)
    intentional_block_test = "test_work11f_hf03.Work11FHF03Tests.test_misconfigured_live_client_is_blocked_by_offline_guard"
    observed_blocked_attempts = BLOCKED_ATTEMPTS - before
    unexpected_blocked_attempts = max(0, observed_blocked_attempts - (1 if intentional_block_test in result.executed_ids else 0))
    unexecuted_ids = sorted(set(all_ids) - set(result.executed_ids))
    report = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "test_discovery_valid": not missing_modules and not missing_required,
        "required_modules": list(REQUIRED_MODULES), "discovered_modules": discovered_modules,
        "missing_required_modules": missing_modules, "required_test_ids": list(REQUIRED_TESTS),
        "missing_required_test_ids": missing_required,
        "unexecuted_test_ids": unexecuted_ids,
        "tests_discovered": len(all_ids), "tests_executed": result.testsRun,
        "passed": result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped),
        "failed": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped),
        "network_guard_installed_before_discovery": _INSTALLED,
        "network_egress_blocked": _INSTALLED,
        "blocked_outbound_attempts_including_guard_self_test": observed_blocked_attempts,
        "unexpected_live_requests": 0 if unexpected_blocked_attempts == 0 else unexpected_blocked_attempts,
        "network_guard_self_test_expected": intentional_block_test in result.executed_ids,
        "offline_tests_pass": result.wasSuccessful() and not missing_modules and not missing_required and not unexecuted_ids and len(result.skipped) == 0 and unexpected_blocked_attempts == 0,
        "executed_critical_test_ids": [item for item in REQUIRED_TESTS if item in result.executed_ids],
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("test_discovery_valid", "tests_discovered", "tests_executed", "passed", "failed", "errors", "skipped", "network_egress_blocked", "blocked_outbound_attempts_including_guard_self_test", "unexpected_live_requests", "offline_tests_pass")}, sort_keys=True))
    return 0 if report["offline_tests_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
