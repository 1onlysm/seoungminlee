import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from options_collector.parser import parse_payload
from options_collector.quality import inspect_quality
from options_collector.registry import get_symbol
from work11f.revalidate import (ANDROID_FIELDS, PRIORITY, android_contract_check,
    make_android_records, read_quality_schema, run, write_android_csv)
from work11f.oracle import analyze_csv


def response(symbol="NVDA", *, volume="0", put_volume="--", call_oi=None, put_oi="0"):
    return json.dumps({"status": {"rCode": 200}, "data": {"symbol": symbol,
        "totalRecord": 2, "table": {"rows": [
            {"expirygroup": "December 18, 2026"},
            {"strike": "180.00", "drillDownURL": f"/option-chain/{symbol.lower()}--261218c00180000",
             "c_Option": f"{symbol}  261218C00180000", "p_Option": f"{symbol}  261218P00180000",
             "c_Volume": volume, "p_Volume": put_volume,
             "c_Openinterest": call_oi, "p_Openinterest": put_oi}]} }}).encode()


def actual_quality(symbol="NVDA", **kwargs):
    body = response(symbol, **kwargs)
    parsed = parse_payload(body, get_symbol(symbol))
    return inspect_quality(parsed, body, 200, 200, "2026-12-09T12:00:00Z")


class Work11FHF01SchemaTests(unittest.TestCase):
    def test_actual_work04r_quality_schema_fields_are_adapted(self):
        q = actual_quality()
        self.assertEqual({"contract_count", "taxonomy_counts", "observation_count", "observation_rate",
                          "missing_or_unobserved_count", "missing_or_unobserved_rate", "explicit_zero_count", "missing_types"},
                         set(q["volume_oi"]["c_Volume"]))
        view = read_quality_schema(q, 1)
        self.assertIs(view["totalRecord_matches_expected_scope"], True)
        self.assertEqual(0, view["volume_oi"]["c_Volume"]["missing_or_unobserved_count"])

    def test_observation_rate_and_missing_counter_agree(self):
        view = read_quality_schema(actual_quality(put_volume="--"), 1)
        self.assertEqual(1, view["volume_oi"]["p_Volume"]["missing_or_unobserved_count"])
        self.assertEqual(0.0, view["volume_oi"]["p_Volume"]["observation_rate"])

    def test_parser_integrity_scope_count_field_is_read_from_nested_location(self):
        q = actual_quality()
        self.assertNotIn("total_record_matches", q)
        self.assertTrue(read_quality_schema(q, 1)["totalRecord_matches_expected_scope"])

    def test_optional_quality_metadata_may_be_absent(self):
        q = actual_quality()
        for field in ("distributions", "option_chain_timestamp", "underlying_last_trade_raw", "underlying_quote_time_et"):
            q.pop(field, None)
        self.assertTrue(read_quality_schema(q, 1)["parser_integrity"]["ok"])

    def test_missing_required_quality_metric_is_rejected(self):
        q = actual_quality(); del q["volume_oi"]["c_Volume"]["missing_or_unobserved_count"]
        with self.assertRaisesRegex(ValueError, "QUALITY_SCHEMA_MISMATCH:volume_oi.c_Volume.missing_or_unobserved_count"):
            read_quality_schema(q, 1)

    def test_malformed_quality_field_types_are_rejected(self):
        q = actual_quality(); q["volume_oi"]["c_Volume"]["observation_rate"] = "100%"
        with self.assertRaisesRegex(ValueError, "QUALITY_SCHEMA_MISMATCH:volume_oi.c_Volume.observation_rate"):
            read_quality_schema(q, 1)

    def test_explicit_missing_and_observed_zero_are_not_collapsed(self):
        body = response(); parsed = parse_payload(body, get_symbol("NVDA")); records, _ = make_android_records("NVDA", parsed)
        self.assertEqual("0", records[0]["volume"])
        self.assertEqual("", records[1]["volume"])
        self.assertEqual("0", records[1]["open_interest"])
        quality = inspect_quality(parsed, body, 200, 200)
        self.assertEqual(1, quality["volume_oi"]["c_Volume"]["explicit_zero_count"])
        self.assertEqual(1, quality["volume_oi"]["p_Volume"]["missing_or_unobserved_count"])

    def test_observed_zero_oi_is_preserved(self):
        body = response(call_oi="0"); parsed = parse_payload(body, get_symbol("NVDA")); records, _ = make_android_records("NVDA", parsed)
        self.assertEqual("0", records[0]["open_interest"])
        self.assertEqual("0", records[1]["open_interest"])

    def test_duplicate_contract_identity_is_audited(self):
        parsed = parse_payload(response(), get_symbol("NVDA")); parsed.rows.append(dict(parsed.rows[0]))
        records, audit = make_android_records("NVDA", parsed)
        self.assertEqual(2, len(records))
        self.assertEqual(2, audit["exact_duplicate_contract_rows_removed"])

    def test_scope_mismatch_blocks_export_and_does_not_claim_pagination(self):
        client = SimpleNamespace(fetch_once=lambda symbol: SimpleNamespace(symbol=symbol, http_status=200, api_rcode=200, body=response(symbol), error_type=None, error_detail=None))
        real_inspect = inspect_quality
        def incomplete(*args, **kwargs):
            q = real_inspect(*args, **kwargs); q["parser_integrity"]["totalRecord_matches_expected_scope"] = False; return q
        with tempfile.TemporaryDirectory() as d, patch("work11f.revalidate.NasdaqClient", return_value=client), patch("work11f.revalidate.inspect_quality", side_effect=incomplete):
            result = run(Path(d), delay_seconds=0)
            row = result["results"][0]
            self.assertEqual("API_PARTIAL", row["validation_status"])
            self.assertFalse(row["response_scope_count_match"])
            self.assertEqual("UNVERIFIED_NO_PAGINATION_METADATA", row["pagination_complete"])
            self.assertFalse((Path(d) / "NAVI_NVDA_OPTIONS_PROVISIONAL.csv").exists())

    def test_session_date_and_underlying_price_remain_unavailable(self):
        with tempfile.TemporaryDirectory() as d:
            body = response(); parsed = parse_payload(body, get_symbol("NVDA")); records, _ = make_android_records("NVDA", parsed)
            path = Path(d) / "chain.csv"; write_android_csv(path, records); report = analyze_csv(path)
        self.assertEqual("SESSION_DATE_UNAVAILABLE", report["market_session_date"])
        self.assertEqual("PRICE_REFERENCE_UNAVAILABLE", report["underlying_price"])
        self.assertTrue(all(not r["quote_timestamp"] and not r["source_asof_timestamp"] for r in records))

    def test_incorrect_response_ticker_blocks_export(self):
        client = SimpleNamespace(fetch_once=lambda symbol: SimpleNamespace(symbol=symbol, http_status=200, api_rcode=200, body=response("QQQ"), error_type=None, error_detail=None))
        with tempfile.TemporaryDirectory() as d, patch("work11f.revalidate.NasdaqClient", return_value=client):
            result = run(Path(d), delay_seconds=0)
            row = result["results"][0]
            self.assertEqual("API_PARTIAL", row["validation_status"])
            self.assertIn("RESPONSE_SYMBOL_MISMATCH_OR_UNAVAILABLE", row["android_csv_contract"]["issues"])
            self.assertFalse((Path(d) / "NAVI_NVDA_OPTIONS_PROVISIONAL.csv").exists())

    def test_empty_chain_is_rejected(self):
        empty = json.dumps({"data": {"symbol": "NVDA", "totalRecord": 0, "table": {"rows": []}}}).encode()
        client = SimpleNamespace(fetch_once=lambda symbol: SimpleNamespace(symbol=symbol, http_status=200, api_rcode=200, body=empty, error_type=None, error_detail=None))
        with tempfile.TemporaryDirectory() as d, patch("work11f.revalidate.NasdaqClient", return_value=client):
            result = run(Path(d), delay_seconds=0)
            self.assertEqual("API_PARTIAL", result["results"][0]["validation_status"])
            self.assertIn("NO_CONTRACT_ROWS", result["results"][0]["android_csv_contract"]["issues"])
            self.assertFalse((Path(d) / "NAVI_NVDA_OPTIONS_PROVISIONAL.csv").exists())

    def test_missing_contract_symbol_is_not_fabricated(self):
        body = response(); root = json.loads(body); root["data"]["table"]["rows"][1]["p_Option"] = "--"
        parsed = parse_payload(json.dumps(root), get_symbol("NVDA"))
        with self.assertRaisesRegex(ValueError, "CONTRACT_IDENTITY_UNAVAILABLE:PUT"):
            make_android_records("NVDA", parsed)

    def test_verified_call_route_slug_is_preserved_as_provider_identifier(self):
        body = response(); root = json.loads(body); root["data"]["table"]["rows"][1]["c_Option"] = "--"
        parsed = parse_payload(json.dumps(root), get_symbol("NVDA"))
        records, audit = make_android_records("NVDA", parsed)
        call = next(row for row in records if row["side"] == "CALL")
        self.assertEqual("nvda--261218c00180000", call["contract_identifier"])
        self.assertEqual("", call["option_symbol"])
        self.assertEqual(1, audit["provider_route_identifiers_used"])

    def test_route_identity_components_must_match_expiration_strike_and_side(self):
        body = response(); root = json.loads(body)
        root["data"]["table"]["rows"][1]["c_Option"] = "--"
        root["data"]["table"]["rows"][1]["drillDownURL"] = "/option-chain/nvda--261219c00180000"
        parsed = parse_payload(json.dumps(root), get_symbol("NVDA"))
        with self.assertRaisesRegex(ValueError, "CONTRACT_IDENTITY_UNAVAILABLE:CALL"):
            make_android_records("NVDA", parsed)

    def test_output_csv_matches_android_headers_and_utf8(self):
        parsed = parse_payload(response(), get_symbol("NVDA")); records, _ = make_android_records("NVDA", parsed)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "options.csv"; write_android_csv(path, records)
            self.assertFalse(path.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertIn(",".join(ANDROID_FIELDS).encode(), path.read_bytes().splitlines()[0])
        self.assertTrue(android_contract_check("NVDA", records)["compatible"])


if __name__ == "__main__":
    unittest.main()
