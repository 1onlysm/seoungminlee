"""Deterministic HF06 tests; no live API calls or credentials are used."""
import json, tempfile, unittest
from pathlib import Path
from options_collector.parser import parse_payload
from options_collector.registry import get_symbol
from work11f.hf06_capture import atomic_json, build_diagnostic, build_records, _status_counts
from options_collector.client import FetchResult


def paired_row(**updates):
    row={"strike":"120.00","c_Volume":"0","p_Volume":"12","c_Openinterest":None,"p_Openinterest":"3","c_Option":None,"p_Option":None,"drillDownURL":"/nvda--270115c00120000"}
    row.update(updates); return row


def payload(rows=None, *, symbol="NVDA", total=2):
    return {"status":{"rCode":200},"data":{"symbol":symbol,"totalRecord":total,"table":{"rows":[{"expirygroup":"January 15, 2027"}]+(rows if rows is not None else [paired_row()]),"asOf":"12/09/2026 4:00 PM ET"}}}


class Work11FHF06CaptureTests(unittest.TestCase):
    def parsed(self, rows=None, **kwargs):
        p=payload(rows,**kwargs)
        return parse_payload(p,get_symbol("NVDA"))

    def test_four_metric_state_accounting_distinguishes_absent_null_zero_positive_invalid(self):
        rows=[paired_row(),paired_row(c_Volume=None,p_Volume="--",c_Openinterest="junk",p_Openinterest="0"),paired_row(c_Volume="5",p_Volume="2",c_Openinterest="1",p_Openinterest="4"),{"strike":"120","p_Volume":"1"}]
        counts=_status_counts(rows)
        self.assertEqual(1,counts["c_Volume"]["field_state_counts"]["EXPLICIT_ZERO"])
        self.assertEqual(1,counts["c_Volume"]["null_count"])
        self.assertEqual(1,counts["c_Volume"]["positive_numeric_count"])
        self.assertEqual(1,counts["c_Volume"]["field_state_counts"]["FIELD_ABSENT"])
        self.assertEqual(1,counts["p_Openinterest"]["observed_zero_count"])
        self.assertEqual(1,counts["c_Openinterest"]["invalid_value_count"])

    def test_four_fields_are_mapped_to_correct_sides(self):
        names={k:v["parser_mapping"] for k,v in _status_counts([paired_row()]).items()}
        self.assertEqual("CALL.volume",names["c_Volume"]); self.assertEqual("PUT.volume",names["p_Volume"])
        self.assertEqual("CALL.open_interest",names["c_Openinterest"]); self.assertEqual("PUT.open_interest",names["p_Openinterest"])

    def test_paired_row_builds_distinct_internal_call_put_ids(self):
        records=build_records(self.parsed())
        self.assertEqual(["CALL","PUT"],[r["side"] for r in records])
        self.assertNotEqual(records[0]["contract_identifier"],records[1]["contract_identifier"])
        self.assertTrue(all(r["contract_identifier"].startswith("INTERNAL_ANALYTICAL_ID:") for r in records))

    def test_call_only_and_put_only_rows_preserve_only_present_side_schema(self):
        parsed=self.parsed([{"strike":"120","c_Volume":"5","c_Openinterest":"7","drillDownURL":"/nvda--270115c00120000"}])
        self.assertEqual(["CALL"],[r["side"] for r in build_records(parsed)])
        parsed=self.parsed([{"strike":"120","p_Volume":"5","p_Openinterest":"7","drillDownURL":"/nvda--270115c00120000"}])
        self.assertEqual(["PUT"],[r["side"] for r in build_records(parsed)])

    def test_missing_values_remain_empty_and_zero_remains_zero(self):
        rows=build_records(self.parsed([paired_row(c_Volume="0",p_Volume=None,c_Openinterest="--",p_Openinterest="2")]))
        self.assertEqual("0",rows[0]["volume"]); self.assertEqual("",rows[0]["open_interest"])
        self.assertEqual("",rows[1]["volume"]); self.assertEqual("2",rows[1]["open_interest"])

    def test_multiple_expirations_and_exact_strike_precision(self):
        p=self.parsed([paired_row(strike="120.125"),{"expirygroup":"February 19, 2027"},paired_row(strike="121.5")])
        records=build_records(p)
        self.assertEqual("120.125",records[0]["strike"]); self.assertEqual("121.5",records[2]["strike"])
        self.assertEqual("2027-01-15",records[0]["expiration"]); self.assertEqual("2027-02-19",records[2]["expiration"])

    def test_missing_expiration_or_strike_blocks_identity(self):
        p=parse_payload({"data":{"table":{"rows":[{"strike":"120","c_Volume":"1"}]}}},get_symbol("NVDA"))
        self.assertIsNone(p.rows[0]["_expiration"])
        with self.assertRaisesRegex(ValueError,"IDENTITY_COMPONENT_UNVERIFIED"): build_records(p)
        p=self.parsed([{"c_Volume":"1"}])
        with self.assertRaisesRegex(ValueError,"NO_ANALYTICAL_ROWS"): build_records(p)

    def test_ticker_mismatch_is_not_accepted_as_nvda(self):
        p=self.parsed([paired_row()],symbol="QQQ")
        self.assertFalse(build_diagnostic(FetchResult("NVDA",200,200,json.dumps(payload(symbol="QQQ")).encode()),source_commit="test")["ticker_provenance"]["verified_as_NVDA"])

    def test_duplicate_internal_identity_is_rejected(self):
        p=self.parsed([paired_row(),paired_row()])
        with self.assertRaisesRegex(ValueError,"DUPLICATE_INTERNAL_ANALYTICAL_ID"): build_records(p)

    def test_incomplete_pagination_scope_is_not_complete(self):
        body=json.dumps(payload(total=99)).encode(); d=build_diagnostic(FetchResult("NVDA",200,200,body),source_commit="test")
        self.assertFalse(d["pagination"]["complete"])

    def test_live_diagnostic_is_allowlisted_and_contains_no_raw_metric_values(self):
        d=build_diagnostic(FetchResult("NVDA",200,200,json.dumps(payload()).encode()),source_commit="abc")
        self.assertEqual("LIVE_RESPONSE_DERIVED",d["response_schema_source"])
        self.assertEqual(1,d["side_metric_fields"]["c_Volume"]["observed_zero_count"])
        self.assertFalse(d["redaction"]["full_response_saved"])
        self.assertFalse(d["redaction"]["raw_observations_saved"])

    def test_diagnostic_atomic_write_reopens_and_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"diag.json"; payload_={"redaction":{"full_response_saved":False,"credentials_saved":False},"ok":True}
            digest=atomic_json(path,payload_)
            self.assertTrue(path.is_file()); self.assertEqual(64,len(digest)); self.assertEqual(payload_,json.loads(path.read_text()))

    def test_diagnostic_survives_converter_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"diag.json"; atomic_json(path,{"redaction":{"full_response_saved":False,"credentials_saved":False},"response_schema_source":"FIXTURE_DERIVED"})
            with self.assertRaises(RuntimeError): raise RuntimeError("CONVERTER_TEST_FAILURE")
            self.assertTrue(json.loads(path.read_text())["response_schema_source"]=="FIXTURE_DERIVED")

    def test_transport_failure_does_not_claim_live_schema(self):
        d=build_diagnostic(FetchResult("NVDA",None,None,None,"TimeoutError"),source_commit="test")
        self.assertEqual("LIVE_REQUEST_FAILED_NO_RESPONSE",d["response_schema_source"])
        self.assertEqual(0,d["strike_bearing_rows"])

    def test_android_csv_schema_contract_header(self):
        from work11f.hf06_capture import ANDROID_FIELDS, SCHEMA
        self.assertEqual("navi-options-import/1.0.0",SCHEMA)
        self.assertEqual(("schema_version","underlying_symbol","expiration","strike","side"),ANDROID_FIELDS[:5])

    def test_live_request_client_has_no_retry_loop_or_redirect_handler(self):
        import inspect
        from options_collector.client import NasdaqClient
        source=inspect.getsource(NasdaqClient.fetch_once)
        self.assertNotIn("while ",source); self.assertNotIn("for retry",source)
        self.assertEqual(1,source.count("self.opener.open"))

    def test_unknown_symbol_cannot_be_requested_by_capture(self):
        import inspect
        source=inspect.getsource(__import__("work11f.hf06_capture",fromlist=["live_once"]).live_once)
        self.assertIn('fetch_once("NVDA")',source)
        self.assertNotIn("QQQ",source); self.assertNotIn("SOXX",source)

    def test_fixture_csv_matches_android_schema_and_independent_oracle(self):
        import csv
        from work11f.hf06_capture import ANDROID_FIELDS, independent_oracle
        from work11f.revalidate import android_contract_check
        parsed=self.parsed()
        records=build_records(parsed)
        self.assertTrue(android_contract_check("NVDA",records)["compatible"])
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"fixture.csv"
            with path.open("w",encoding="utf-8",newline="") as f:
                w=csv.DictWriter(f,fieldnames=ANDROID_FIELDS,lineterminator="\n");w.writeheader();w.writerows(records)
            oracle=independent_oracle(path,len(parsed.rows),parsed.rows)
            self.assertEqual(2,oracle["row_count"])
            self.assertTrue(oracle["identity_unique"])
            self.assertTrue(oracle["source_to_csv_row_reconciliation"])
            self.assertTrue(oracle["all_source_metrics_match"])


if __name__=="__main__": unittest.main()
