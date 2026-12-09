import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from work11f.diagnostic import OUTPUT_NAME, build_schema_report, build_source_derived_report, run_once


def body_with_nested_contracts():
    return json.dumps({
        "status": {"rCode": 200},
        "private": {"access_token": "never-write-this-secret"},
        "data": {"symbol": "NVDA", "totalRecord": 3, "table": {
            "asOf": "2026-12-09T12:00:00Z", "rows": [
                {"expirygroup": "December 18, 2026"},
                {"strike": "180.125", "drillDownURL": "/option-chain/nvda--261218c00180125",
                 "c_Volume": "0", "p_Volume": "--", "c_Openinterest": "7", "p_Openinterest": "3",
                 "contracts": {"call": {"optionSymbol": "NVDA 261218C00180125"},
                               "put": {"contractSymbol": "NVDA 261218P00180125"}}},
                {"strike": "181.00", "drillDownURL": "/option-chain/nvda--261218c00181000",
                 "c_Volume": "1", "p_Volume": "2", "c_Openinterest": "3", "p_Openinterest": "4",
                 "contracts": {"call": {"optionSymbol": "NVDA 261218C00181000"},
                               "put": {"contractSymbol": "NVDA 261218P00181000"}}},
            ]}},
    }).encode()


class Work11FHF02DiagnosticTests(unittest.TestCase):
    def build(self, body="DEFAULT"):
        actual = body_with_nested_contracts() if body == "DEFAULT" else body
        return build_schema_report(actual, http_status=200,
            api_rcode=200, request_started_utc="2026-12-09T12:00:00+00:00",
            request_completed_utc="2026-12-09T12:00:01+00:00")

    def test_report_names_actual_known_contract_array_and_source_paths(self):
        report = self.build()
        self.assertEqual(OUTPUT_NAME, report["report_name"])
        self.assertEqual("$.data.table.rows", report["contract_array_location"])
        paths = {item["path"] for item in report["verified_identity_field_paths"]}
        self.assertIn("$.data.table.rows[*].drillDownURL", paths)
        self.assertIn("$.data.table.rows[*].contracts.call.optionSymbol", paths)
        self.assertIn("$.data.table.rows[*].contracts.put.contractSymbol", paths)

    def test_call_put_examples_are_bounded_and_side_labeled(self):
        report = self.build()
        self.assertLessEqual(len(report["identity_examples"]["CALL"]), 2)
        self.assertLessEqual(len(report["identity_examples"]["PUT"]), 2)
        self.assertEqual(2, report["missing_identity_components"]["call_route_identity_count"])
        self.assertEqual(2, report["call_put_structure"]["counts_by_route_side"]["CALL"])

    def test_unrelated_secret_values_and_raw_payload_are_not_retained(self):
        report = self.build()
        serialized = json.dumps(report)
        self.assertNotIn("never-write-this-secret", serialized)
        self.assertNotIn("access_token", serialized)
        self.assertNotIn("December 18, 2026", serialized)
        self.assertNotIn("180.125", serialized)
        self.assertTrue(report["redaction"]["raw_response_saved"] is False)
        self.assertTrue(report["redaction"]["arbitrary_field_values_saved"] is False)

    def test_missing_standard_identity_fields_are_counted_without_silent_fallback(self):
        root = json.loads(body_with_nested_contracts())
        row = root["data"]["table"]["rows"][1]
        row.pop("c_Option", None); row.pop("p_Option", None)
        report = self.build(json.dumps(root).encode())
        self.assertEqual(2, report["missing_identity_components"]["call_option_field_missing_or_empty"])
        self.assertEqual(2, report["missing_identity_components"]["put_option_field_missing_or_empty"])
        self.assertEqual("CONVERTER_REJECTED", report["conversion_result"])
        self.assertEqual("CONTRACT_IDENTITY_UNAVAILABLE:PUT", report["conversion_error_category"])

    def test_field_types_are_reported_without_field_values(self):
        report = self.build()
        found = {x["path"]: x["type"] for x in report["direct_structure"] if x["path"] == "$.data.table" for x in x["fields"]}
        self.assertEqual("array", found["$.data.table.rows"])
        self.assertEqual("string", found["$.data.table.asOf"])

    def test_timestamp_and_pagination_are_reported_as_paths_and_types_only(self):
        report = self.build()
        self.assertIn({"path": "$.data.table.asOf", "type": "string"}, report["timestamp_field_paths"])
        self.assertIn({"path": "$.data.totalRecord", "type": "number"}, report["pagination_metadata_field_paths"])
        self.assertEqual("SOURCE_TIMESTAMP_FIELD_PRESENT_UNVERIFIED", report["source_timestamp_availability"])

    def test_no_body_produces_bounded_no_data_diagnostic(self):
        report = self.build(None)
        self.assertEqual("NO_BODY", report["response_parse_status"])
        self.assertEqual("BLOCKED_NO_RESPONSE_BODY", report["conversion_result"])
        self.assertFalse(report["redaction"]["raw_response_saved"])

    def test_source_only_report_cannot_claim_live_schema_or_status(self):
        report = build_source_derived_report()
        self.assertEqual("SOURCE_DERIVED_PLUS_PRIOR_HF01_SANITIZED_FAILURE; NO_HF02_LIVE_RESPONSE_PRESERVED", report["evidence_origin"])
        self.assertEqual("UNAVAILABLE_RESPONSE_NOT_PRESERVED", report["live_api_http_status"])
        self.assertIn("p_Option", " ".join(report["call_put_paths"]))
        self.assertEqual(0, report["redaction"]["live_identifier_examples"])
        self.assertIn("PUT_REPRESENTATION_REMAINS_UNRESOLVED", report["conversion_status"])

    def test_live_runner_invokes_the_client_once_and_persists_only_report(self):
        body = body_with_nested_contracts()
        class FakeClient:
            def __init__(self, timeout): self.calls = []
            def fetch_once(self, symbol):
                self.calls.append(symbol)
                return SimpleNamespace(body=body, http_status=200, api_rcode=200, error_type=None)
        client = FakeClient(timeout=30)
        with tempfile.TemporaryDirectory() as d, patch("work11f.diagnostic.NasdaqClient", return_value=client):
            report = run_once(Path(d))
            written = json.loads((Path(d) / OUTPUT_NAME).read_text(encoding="utf-8"))
            self.assertEqual(["NVDA"], client.calls)
            self.assertEqual(1, report["request_attempts"])
            self.assertEqual("CONVERTER_REJECTED", written["conversion_result"])
            self.assertEqual("CONTRACT_IDENTITY_UNAVAILABLE:PUT", written["conversion_error_category"])
            self.assertEqual([OUTPUT_NAME], [p.name for p in Path(d).iterdir()])


if __name__ == "__main__":
    unittest.main()
