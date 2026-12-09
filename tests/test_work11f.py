import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from options_collector.parser import parse_payload
from options_collector.registry import get_symbol
from work11f.oracle import analyze_csv, analyze_records
from work11f.revalidate import ANDROID_FIELDS, SCHEMA, SYMBOLS, android_contract_check, iso_expiration, make_android_records, run, write_android_csv


class Work11FAndroidCsvTests(unittest.TestCase):
    def payload(self):
        return {
            "data": {"symbol": "NVDA", "table": {"totalRecord": 1, "rows": [{
                "expiryDate": "2026-12-18", "strikePrice": "180.00",
                "c_Option": "NVDA  261218C00180000", "p_Option": "NVDA  261218P00180000",
                "c_Volume": "1,250", "p_Volume": "0", "c_Openinterest": "12,000", "p_Openinterest": "--",
            }]}}
        }

    def test_android_contract_expands_realistic_paired_source_row(self):
        parsed = parse_payload(self.payload(), get_symbol("NVDA"))
        records, duplicate_info = make_android_records("NVDA", parsed)
        self.assertTrue(parsed.schema_ok)
        self.assertEqual(2, len(records))
        self.assertEqual(["CALL", "PUT"], [r["side"] for r in records])
        self.assertEqual({"NVDA"}, {r["underlying_symbol"] for r in records})
        self.assertEqual("1,250", records[0]["volume"])
        self.assertEqual("0", records[1]["volume"])
        self.assertEqual("", records[1]["open_interest"])
        self.assertEqual("", records[0]["source_asof_timestamp"])
        self.assertEqual({"exact_duplicate_contract_rows_removed": 0, "conflicting_duplicate_contract_keys": 0, "provider_route_identifiers_used": 0}, duplicate_info)
        self.assertTrue(android_contract_check("NVDA", records)["compatible"])

    def test_expiration_group_heading_and_inline_expiration_are_accepted(self):
        self.assertEqual("2026-12-18", iso_expiration("December 18, 2026"))
        self.assertEqual("2026-12-18", iso_expiration("2026-12-18"))

    def test_exact_duplicate_observation_is_removed_audibly(self):
        parsed = parse_payload(self.payload(), get_symbol("NVDA"))
        parsed.rows.append(dict(parsed.rows[0]))
        records, audit = make_android_records("NVDA", parsed)
        self.assertEqual(2, len(records))
        self.assertEqual(2, audit["exact_duplicate_contract_rows_removed"])

    def test_conflicting_duplicate_contract_key_is_rejected(self):
        parsed = parse_payload(self.payload(), get_symbol("NVDA"))
        other = dict(parsed.rows[0]); other["c_Volume"] = "999"
        parsed.rows.append(other)
        with self.assertRaisesRegex(ValueError, "CONFLICTING_DUPLICATE_CONTRACT_KEY"):
            make_android_records("NVDA", parsed)

    def test_independent_oracle_keeps_missing_distinct_from_zero(self):
        records = [
            {"underlying_symbol": "QQQ", "expiration": "2026-12-18", "strike": "500", "side": "CALL", "volume": "10", "open_interest": "2"},
            {"underlying_symbol": "QQQ", "expiration": "2026-12-18", "strike": "500", "side": "PUT", "volume": "0", "open_interest": ""},
            {"underlying_symbol": "QQQ", "expiration": "2027-01-15", "strike": "510", "side": "CALL", "volume": "", "open_interest": "3"},
            {"underlying_symbol": "QQQ", "expiration": "2027-01-15", "strike": "510", "side": "PUT", "volume": "30", "open_interest": "6"},
        ]
        result = analyze_records(records)
        self.assertEqual(4, result["contracts"])
        self.assertEqual(2, result["call_contracts"])
        self.assertEqual(2, result["put_contracts"])
        self.assertEqual("10", result["observed_totals"]["call_volume"])
        self.assertEqual("30", result["observed_totals"]["put_volume"])
        self.assertEqual("3", result["volume_pcr"])
        self.assertEqual(1, result["missing_counts"]["call_volume"])
        self.assertEqual(1, result["missing_counts"]["put_open_interest"])
        self.assertEqual("SESSION_DATE_UNAVAILABLE", result["market_session_date"])
        self.assertEqual("PRICE_REFERENCE_UNAVAILABLE", result["underlying_price"])

    def test_csv_roundtrip_uses_android_schema_and_oracle_values(self):
        parsed = parse_payload(self.payload(), get_symbol("NVDA"))
        records, _ = make_android_records("NVDA", parsed)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "NVDA_options_chain.csv"
            write_android_csv(path, records)
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            with path.open(encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(tuple(ANDROID_FIELDS), tuple(reader.fieldnames))
            result = analyze_csv(path)
            self.assertEqual("NVDA", result["symbol"])
            self.assertEqual(2, result["contracts"])
            self.assertEqual("1250", result["observed_totals"]["call_volume"])
            self.assertEqual("0", result["observed_totals"]["put_volume"])
            self.assertEqual(1, result["missing_counts"]["put_open_interest"])
            self.assertEqual("0", result["volume_pcr"])

    def test_run_attempts_only_three_priority_symbols_once_after_failures(self):
        client = SimpleNamespace(fetch_once=lambda symbol: SimpleNamespace(
            symbol=symbol, http_status=403, api_rcode=None, body=None, error_type="HTTP_ERROR", error_detail="redacted"
        ))
        with tempfile.TemporaryDirectory() as temporary, patch("work11f.revalidate.NasdaqClient", return_value=client):
            result = run(Path(temporary), delay_seconds=0)
        self.assertEqual(["NVDA", "QQQ", "SOXX"], [item["symbol"] for item in result["results"]])
        self.assertEqual(3, sum(item["request_attempts"] for item in result["results"]))
        self.assertTrue(all(item["validation_status"] == "API_FAILED" for item in result["results"]))
        self.assertEqual({"NVDA": False, "QQQ": False, "SOXX": False}, result["priority_csv_ready"])

    def test_wrong_contract_root_blocks_ticker_csv(self):
        records = [{
            "schema_version": SCHEMA, "underlying_symbol": "NVDA", "expiration": "2026-12-18",
            "strike": "180.00", "side": "CALL", "option_symbol": "QQQ261218C00180000",
            "contract_identifier": "QQQ261218C00180000", "root": "QQQ", "volume": "1",
            "open_interest": "2", "quote_timestamp": "", "source_asof_timestamp": "",
        }]
        result = android_contract_check("NVDA", records)
        self.assertFalse(result["compatible"])
        self.assertIn("CONTRACT_ROOT_MISMATCH_OR_UNAVAILABLE", result["issues"])

    def test_client_exception_does_not_skip_remaining_symbols(self):
        calls = []
        def fetch(symbol):
            calls.append(symbol)
            if len(calls) == 1:
                raise OSError("connection reset")
            return SimpleNamespace(symbol=symbol, http_status=403, api_rcode=None, body=None, error_type="HTTP_ERROR", error_detail=None)
        client = SimpleNamespace(fetch_once=fetch)
        with tempfile.TemporaryDirectory() as temporary, patch("work11f.revalidate.NasdaqClient", return_value=client):
            result = run(Path(temporary), delay_seconds=0)
        self.assertEqual(list(SYMBOLS), calls)
        self.assertEqual("API_FAILED", result["results"][0]["validation_status"])
        self.assertEqual("OSError", result["results"][0]["error_type"])
        self.assertEqual(3, sum(row["request_attempts"] for row in result["results"]))


if __name__ == "__main__":
    unittest.main()
