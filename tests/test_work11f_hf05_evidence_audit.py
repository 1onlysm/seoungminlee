"""Regression checks for provenance-safe historical evidence classification."""
import unittest
from pathlib import Path

from work11f.hf05_evidence import build_evidence_report, build_next_capture_contract

ROOT = Path(__file__).resolve().parents[1]


class Work11FHF05EvidenceAuditTests(unittest.TestCase):
    def test_live_diagnostic_hash_and_source_are_preserved(self):
        report = build_evidence_report(ROOT)
        self.assertEqual("LIVE_RESPONSE_DERIVED", report["hf03_live_diagnostic"]["source"])
        self.assertEqual("3db55346115dea543e9aaba4e1f79affb447daf3b4644c6e3f5b963f4eeaa40e",
                         report["hf03_live_diagnostic"]["sha256"])

    def test_uncaptured_side_fields_remain_not_captured(self):
        report = build_evidence_report(ROOT)
        for state in report["hf03_live_diagnostic"]["side_metric_field_status"].values():
            self.assertEqual("FIELD_NOT_CAPTURED", state)

    def test_synthetic_fixture_is_not_promoted_to_nvda_evidence(self):
        report = build_evidence_report(ROOT)
        fixture = next(x for x in report["historical_sources"] if "synthetic_chain.json" in x["location"])
        self.assertTrue(fixture["contains_four_side_fields"])
        self.assertFalse(fixture["raw_observations_preserved"])
        self.assertEqual("FIXTURE_DERIVED_NOT_MARKET_EVIDENCE", fixture["classification"])
        self.assertFalse(report["historical_nvda_real_data_found"])

    def test_internal_key_is_blocked_until_live_components_verified(self):
        report = build_evidence_report(ROOT)
        self.assertEqual("NO", report["internal_identity"]["current_nvda_eligibility"])
        self.assertFalse(report["nvda_full_csv_ready"])

    def test_next_capture_is_spec_only_and_hf05_makes_no_request(self):
        contract = build_next_capture_contract()
        self.assertFalse(contract["authorized_in_hf05"])
        self.assertEqual("SPECIFICATION_ONLY_NOT_EXECUTED", contract["execution_status"])
        report = build_evidence_report(ROOT)
        self.assertEqual(0, report["market_data_api_request_count"])


if __name__ == "__main__":
    unittest.main()
