import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from work11f.diagnostic import (FIXTURE_OUTPUT_NAME, LIVE_OUTPUT_NAME, build_schema_report,
    capture_then_convert, run_live_once)


def fixture_body():
    return json.dumps({"status": {"rCode": 200}, "private": {"access_token": "do-not-retain"},
        "data": {"symbol": "NVDA", "totalRecord": 2, "table": {"asOf": "fixture-time",
            "rows": [{"expirygroup": "December 18, 2026"},
                {"strike": "180.125", "drillDownURL": "/option-chain/nvda--261218c00180125",
                 "c_Option": "NVDA 261218C00180125", "p_Option": "NVDA 261218P00180125",
                 "c_Volume": "0", "p_Volume": "--", "c_Openinterest": "7", "p_Openinterest": "3",
                 "contracts": {"call": {"optionSymbol": "NVDA 261218C00180125"},
                               "put": {"contractSymbol": "NVDA 261218P00180125"}}}]}}}).encode()


class HF02DiagnosticCompatibilityTests(unittest.TestCase):
    def test_report_names_contract_array_and_nested_identity_paths(self):
        report = build_schema_report(fixture_body(), evidence_source="FIXTURE_DERIVED", http_status=200, api_rcode=200)
        self.assertEqual("$.data.table.rows", report["contract_array_location"])
        self.assertEqual("FIXTURE_DERIVED", report["evidence_source"])
        paths = {item["path"] for item in report["identity_field_paths"]}
        self.assertIn("$.data.table.rows[*].drillDownURL", paths)
        self.assertIn("$.data.table.rows[*].contracts.call.optionSymbol", paths)
        self.assertIn("$.data.table.rows[*].contracts.put.contractSymbol", paths)

    def test_call_put_examples_are_bounded_and_side_labeled(self):
        report = build_schema_report(fixture_body(), evidence_source="FIXTURE_DERIVED")
        self.assertLessEqual(len(report["identity_examples"]["CALL"]), 2)
        self.assertLessEqual(len(report["identity_examples"]["PUT"]), 2)
        self.assertEqual(1, report["call_put_structure"]["drilldownurl"]["route_count_by_side"]["CALL"])

    def test_unrelated_secret_and_market_values_are_not_retained(self):
        report = build_schema_report(fixture_body(), evidence_source="FIXTURE_DERIVED")
        encoded = json.dumps(report)
        for forbidden in ("do-not-retain", "access_token", "fixture-time", "180.125"):
            self.assertNotIn(forbidden, encoded)
        self.assertFalse(report["redaction"]["raw_response_saved"])

    def test_missing_identity_fields_are_reported_before_converter_rejects(self):
        body = json.loads(fixture_body()); row = body["data"]["table"]["rows"][1]
        row.pop("c_Option"); row.pop("p_Option"); row.pop("drillDownURL")
        with tempfile.TemporaryDirectory() as d:
            report = capture_then_convert(json.dumps(body).encode(), Path(d), evidence_source="FIXTURE_DERIVED", http_status=200, api_rcode=200)
            written = json.loads((Path(d) / FIXTURE_OUTPUT_NAME).read_text())
        self.assertEqual(0, written["call_put_structure"]["call_option"]["present_count"])
        self.assertEqual("CONVERTER_REJECTED", report["conversion_result"])
        self.assertEqual("CONTRACT_IDENTITY_UNAVAILABLE:CALL", report["conversion_error_category"])

    def test_field_types_and_timestamp_pagination_paths_are_reported(self):
        report = build_schema_report(fixture_body(), evidence_source="FIXTURE_DERIVED")
        self.assertIn({"path": "$.data.table.asOf", "type": "string"}, report["timestamp_field_paths"])
        self.assertIn({"path": "$.data.totalRecord", "type": "number"}, report["pagination_field_paths"])
        self.assertEqual("PAGINATION_METADATA_PRESENT_BUT_COMPLETENESS_UNVERIFIED", report["pagination_verdict"])

    def test_no_body_generates_truthful_nonlive_diagnostic(self):
        report = build_schema_report(None, evidence_source="LIVE_RESPONSE_DERIVED", error_type="TimeoutError")
        self.assertEqual("NO_BODY", report["response_parse_status"])
        self.assertEqual("LIVE_RESPONSE_DERIVED", report["evidence_source"])
        self.assertEqual("TimeoutError", report["transport_error_type"])

    def test_fixture_and_live_evidence_sources_are_distinct(self):
        fixture = build_schema_report(fixture_body(), evidence_source="FIXTURE_DERIVED")
        live = build_schema_report(fixture_body(), evidence_source="LIVE_RESPONSE_DERIVED")
        self.assertNotEqual(fixture["evidence_source"], live["evidence_source"])
        self.assertEqual(0, fixture["request_attempts"])
        self.assertEqual(1, live["request_attempts"])

    def test_invalid_json_is_categorized_without_retaining_body(self):
        with tempfile.TemporaryDirectory() as d:
            report = capture_then_convert(b"{not-json", Path(d), evidence_source="FIXTURE_DERIVED", http_status=200, api_rcode=200)
            saved = json.loads((Path(d) / FIXTURE_OUTPUT_NAME).read_text())
        self.assertEqual("INVALID_JSON", saved["response_parse_status"])
        self.assertEqual("BLOCKED_PRECONDITION", report["conversion_result"])
        self.assertNotIn("not-json", json.dumps(saved))

    def test_fake_live_runner_requests_nvda_once_and_persists_allowlisted_report(self):
        body = fixture_body(); client = SimpleNamespace(calls=[])
        def factory(timeout):
            def fetch_once(symbol):
                client.calls.append(symbol)
                return SimpleNamespace(body=body, http_status=200, api_rcode=200, error_type=None)
            return SimpleNamespace(fetch_once=fetch_once)
        with tempfile.TemporaryDirectory() as d:
            report = run_live_once(Path(d), client_factory=factory)
            saved = json.loads((Path(d) / LIVE_OUTPUT_NAME).read_text())
        self.assertEqual(["NVDA"], client.calls)
        self.assertEqual("LIVE_RESPONSE_DERIVED", saved["evidence_source"])
        self.assertEqual(1, saved["request_attempts"])
        self.assertEqual("CONVERTER_ACCEPTED", report["conversion_result"])
