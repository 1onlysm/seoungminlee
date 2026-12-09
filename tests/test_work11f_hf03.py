import json
import tempfile
import unittest
from pathlib import Path

import work11f.offline_runner as offline_runner
from options_collector.parser import parse_payload
from options_collector.registry import get_symbol
from work11f.diagnostic import (FIXTURE_OUTPUT_NAME, capture_then_convert,
    run_fixture_dry_run, run_live_once)
from work11f.revalidate import make_android_records


def fixture_body():
    return json.dumps({"status": {"rCode": 200}, "data": {"symbol": "NVDA", "totalRecord": 1,
        "table": {"rows": [{"expirygroup": "December 18, 2026"},
            {"strike": "180.125", "drillDownURL": "/option-chain/nvda--261218c00180125",
             "c_Option": "NVDA 261218C00180125", "p_Option": "NVDA 261218P00180125",
             "c_Volume": "0", "p_Volume": "--", "c_Openinterest": "7", "p_Openinterest": "3"}]}}}).encode()


class Work11FHF03Tests(unittest.TestCase):
    def test_misconfigured_live_client_is_blocked_by_offline_guard(self):
        before = offline_runner.BLOCKED_ATTEMPTS
        with tempfile.TemporaryDirectory() as d:
            report = run_live_once(Path(d))  # Deliberately omit the injected fake client.
            saved = json.loads((Path(d) / "WORK11F_HF03_NVDA_LIVE_SCHEMA_DIAGNOSTIC.json").read_text())
        self.assertEqual(before + 1, offline_runner.BLOCKED_ATTEMPTS)
        self.assertEqual("NO_BODY", saved["response_parse_status"])
        self.assertEqual("NetworkBlocked", saved["transport_error_type"])
        self.assertEqual(1, report["request_attempts"])

    def test_diagnostic_is_durable_before_converter_failure(self):
        seen = []
        def fail_converter(parsed):
            path = output / FIXTURE_OUTPUT_NAME
            self.assertTrue(path.exists() and path.stat().st_size > 0)
            prior = json.loads(path.read_text())
            self.assertEqual("NOT_RUN", prior["conversion_result"])
            seen.append(prior["evidence_source"])
            raise RuntimeError("SIMULATED_CONVERTER_FAILURE")
        with tempfile.TemporaryDirectory() as d:
            output = Path(d)
            report = capture_then_convert(fixture_body(), output, evidence_source="FIXTURE_DERIVED",
                http_status=200, api_rcode=200, converter=fail_converter)
            final = json.loads((output / FIXTURE_OUTPUT_NAME).read_text())
        self.assertEqual(["FIXTURE_DERIVED"], seen)
        self.assertEqual("CONVERTER_REJECTED", final["conversion_result"])
        self.assertEqual("SIMULATED_CONVERTER_FAILURE", final["conversion_error_category"])
        self.assertEqual(report["conversion_result"], final["conversion_result"])

    def test_fixture_sanitization_and_source_label(self):
        body = json.loads(fixture_body()); body["data"]["table"]["rows"][1]["privateKey"] = "fixture-secret"
        report = capture_then_convert(json.dumps(body).encode(), Path(tempfile.mkdtemp()), evidence_source="FIXTURE_DERIVED", http_status=200, api_rcode=200)
        encoded = json.dumps(report)
        self.assertEqual("FIXTURE_DERIVED", report["evidence_source"])
        self.assertNotIn("fixture-secret", encoded)
        self.assertNotIn("privateKey", encoded)
        self.assertFalse(report["redaction"]["raw_response_saved"])

    def test_fixture_dry_run_writes_nonempty_valid_json_and_survives_failure(self):
        with tempfile.TemporaryDirectory() as d:
            report = run_fixture_dry_run(Path(d))
            path = Path(d) / FIXTURE_OUTPUT_NAME
            self.assertTrue(path.exists() and path.stat().st_size > 0)
            parsed = json.loads(path.read_text())
        self.assertEqual("FIXTURE_DERIVED", parsed["evidence_source"])
        self.assertEqual("CONVERTER_REJECTED", parsed["conversion_result"])
        self.assertEqual("FIXTURE_CONVERTER_FAILURE", parsed["conversion_error_category"])
        self.assertEqual(report["report_name"], parsed["report_name"])

    def test_put_route_slug_is_accepted_only_for_put_and_exact_components(self):
        root = json.loads(fixture_body()); row = root["data"]["table"]["rows"][1]
        row["p_Option"] = "--"
        row["drillDownURL"] = "/option-chain/nvda--261218p00180125"
        parsed = parse_payload(json.dumps(root), get_symbol("NVDA"))
        records, _ = make_android_records("NVDA", parsed)
        put = next(record for record in records if record["side"] == "PUT")
        self.assertEqual("nvda--261218p00180125", put["contract_identifier"])
        row["drillDownURL"] = "/option-chain/nvda--261218c00180125"
        parsed = parse_payload(json.dumps(root), get_symbol("NVDA"))
        with self.assertRaisesRegex(ValueError, "CONTRACT_IDENTITY_UNAVAILABLE:PUT"):
            make_android_records("NVDA", parsed)

    def test_missing_expiration_and_strike_are_rejected_not_dropped(self):
        root = json.loads(fixture_body()); row = root["data"]["table"]["rows"][1]
        row["_expiry_group"] = None
        del row["strike"]
        row["strikePrice"] = "--"
        body = json.dumps(root).encode()
        with tempfile.TemporaryDirectory() as d:
            report = capture_then_convert(body, Path(d), evidence_source="FIXTURE_DERIVED", http_status=200, api_rcode=200)
            durable = json.loads((Path(d) / FIXTURE_OUTPUT_NAME).read_text())
        self.assertEqual("CONVERTER_REJECTED", report["conversion_result"])
        self.assertTrue(durable["contract_counts"]["contract_like_rows"] is not None)

    def test_incomplete_pagination_metadata_never_claims_complete_scope(self):
        report = capture_then_convert(fixture_body(), Path(tempfile.mkdtemp()), evidence_source="FIXTURE_DERIVED", http_status=200, api_rcode=200)
        self.assertEqual("PAGINATION_METADATA_PRESENT_BUT_COMPLETENESS_UNVERIFIED", report["pagination_verdict"])


if __name__ == "__main__":
    unittest.main()
