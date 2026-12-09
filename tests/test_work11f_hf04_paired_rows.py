"""Offline regression for the WORK 04-R paired strike-row contract.

Fixtures model the source parser/snapshot fields. They are not presented as a
copy of the unavailable HF03 raw NVDA response.
"""
import json
import unittest

from options_collector.parser import parse_payload
from options_collector.registry import get_symbol
from work11f.revalidate import make_android_records


def paired_payload(rows, *, symbol="NVDA"):
    return {
        "status": {"rCode": 200},
        "data": {"totalRecord": len(rows) + 1, "symbol": symbol, "table": {"rows": rows}},
    }


def strike_row(expiry, strike, *, call_id="NVDA  261218C00180000",
               put_id="NVDA  261218P00180000", route_side="c",
               c_volume="12", p_volume="7", c_oi="20", p_oi="9"):
    yymmdd = expiry[2:4] + expiry[5:7] + expiry[8:10]
    strike_code = f"{int(float(strike) * 1000):08d}"
    route = f"/option-chain/nvda--{yymmdd}{route_side}{strike_code}"
    return {
        "strike": strike,
        "drillDownURL": route,
        "c_Option": call_id,
        "p_Option": put_id,
        "c_Volume": c_volume,
        "p_Volume": p_volume,
        "c_Openinterest": c_oi,
        "p_Openinterest": p_oi,
    }


def parse_rows(*rows):
    source = [{"expirygroup": "December 18, 2026"}, *rows]
    payload = paired_payload(source)
    return parse_payload(json.dumps(payload), get_symbol("NVDA"))


class Work11FHF04PairedRowTests(unittest.TestCase):
    def test_one_source_strike_row_expands_into_distinct_call_and_put(self):
        parsed = parse_rows(strike_row("2026-12-18", "180.00"))
        self.assertEqual(1, len(parsed.rows))
        records, _ = make_android_records("NVDA", parsed)
        self.assertEqual(["CALL", "PUT"], [row["side"] for row in records])
        self.assertEqual(["12", "7"], [row["volume"] for row in records])
        self.assertEqual(["20", "9"], [row["open_interest"] for row in records])
        self.assertEqual(["NVDA  261218C00180000", "NVDA  261218P00180000"],
                         [row["option_symbol"] for row in records])

    def test_shared_expiry_and_strike_keep_side_identity_distinct(self):
        parsed = parse_rows(strike_row("2026-12-18", "180.00"))
        records, _ = make_android_records("NVDA", parsed)
        keys = {(r["underlying_symbol"], r["expiration"], r["strike"], r["side"]) for r in records}
        self.assertEqual(2, len(keys))
        self.assertNotEqual(next(r for r in records if r["side"] == "CALL")["contract_identifier"],
                            next(r for r in records if r["side"] == "PUT")["contract_identifier"])

    def test_expiration_group_changes_analytical_identity(self):
        rows = [
            {"expirygroup": "December 18, 2026"},
            strike_row("2026-12-18", "180.00"),
            {"expirygroup": "December 24, 2026"},
            strike_row("2026-12-24", "180.00", call_id="NVDA  261224C00180000",
                       put_id="NVDA  261224P00180000"),
        ]
        parsed = parse_payload(json.dumps(paired_payload(rows)), get_symbol("NVDA"))
        records, _ = make_android_records("NVDA", parsed)
        self.assertEqual(4, len(records))
        self.assertEqual({"2026-12-18", "2026-12-24"}, {r["expiration"] for r in records})
        self.assertEqual(4, len({(r["underlying_symbol"], r["expiration"], r["strike"], r["side"]) for r in records}))

    def test_missing_option_identifiers_are_not_fabricated_from_call_route(self):
        parsed = parse_rows(strike_row("2026-12-18", "180.00", call_id="--", put_id="--"))
        with self.assertRaisesRegex(ValueError, "CONTRACT_IDENTITY_UNAVAILABLE:PUT"):
            make_android_records("NVDA", parsed)

    def test_call_route_does_not_masquerade_as_put_identity(self):
        parsed = parse_rows(strike_row("2026-12-18", "180.00", put_id="--", route_side="c"))
        with self.assertRaisesRegex(ValueError, "CONTRACT_IDENTITY_UNAVAILABLE:PUT"):
            make_android_records("NVDA", parsed)

    def test_null_values_are_not_replaced_with_zero(self):
        parsed = parse_rows(strike_row("2026-12-18", "180.00", c_volume="0", p_volume="--",
                                       c_oi=None, p_oi="0"))
        records, _ = make_android_records("NVDA", parsed)
        call, put = records
        self.assertEqual("0", call["volume"])
        self.assertEqual("", put["volume"])
        self.assertEqual("", call["open_interest"])
        self.assertEqual("0", put["open_interest"])

    def test_source_row_retains_both_side_fields_even_when_option_ids_are_null(self):
        row = strike_row("2026-12-18", "180.00", call_id=None, put_id=None)
        parsed = parse_rows(row)
        got = parsed.rows[0]
        self.assertIsNone(got["c_Option"])
        self.assertIsNone(got["p_Option"])
        self.assertEqual("12", got["c_Volume"])
        self.assertEqual("7", got["p_Volume"])
        self.assertEqual("20", got["c_Openinterest"])
        self.assertEqual("9", got["p_Openinterest"])

    def test_duplicate_source_strike_rows_are_not_silently_dropped(self):
        parsed = parse_rows(strike_row("2026-12-18", "180.00"),
                            strike_row("2026-12-18", "180.00"))
        records, audit = make_android_records("NVDA", parsed)
        self.assertEqual(2, len(records))
        self.assertEqual(2, audit["exact_duplicate_contract_rows_removed"])
        self.assertEqual(0, audit["conflicting_duplicate_contract_keys"])


if __name__ == "__main__":
    unittest.main()
