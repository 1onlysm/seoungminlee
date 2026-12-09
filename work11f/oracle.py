"""Independent, exact-decimal analysis of Android-compatible options CSVs."""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .revalidate import ANDROID_FIELDS, SCHEMA


def _number(raw):
    if raw is None or not str(raw).strip():
        return None
    try:
        value = Decimal(str(raw).replace(",", "").replace("$", "").strip())
    except InvalidOperation as exc:
        raise ValueError("NUMERIC_INVALID") from exc
    if not value.is_finite() or value < 0:
        raise ValueError("NUMERIC_INVALID")
    return value


def analyze_records(records):
    if not records:
        raise ValueError("NO_RECORDS")
    symbols = {r["underlying_symbol"] for r in records}
    if len(symbols) != 1:
        raise ValueError("MIXED_SYMBOLS")
    symbol = next(iter(symbols))
    call = [r for r in records if r["side"] == "CALL"]
    put = [r for r in records if r["side"] == "PUT"]
    if len(call) + len(put) != len(records):
        raise ValueError("INVALID_SIDE")
    sums = {}
    missing = {}
    coverage = {}
    for measure, field in (("volume", "volume"), ("open_interest", "open_interest")):
        for side, rows in (("call", call), ("put", put)):
            observed = [_number(r[field]) for r in rows]
            valid = [v for v in observed if v is not None]
            sums[f"{side}_{measure}"] = sum(valid, Decimal(0))
            missing[f"{side}_{measure}"] = len(rows) - len(valid)
            coverage[f"{side}_{measure}_coverage_percent"] = (Decimal(len(valid)) * 100 / Decimal(len(rows))) if rows else None
    expirations = defaultdict(lambda: {"contracts": 0, "call_contracts": 0, "put_contracts": 0, "volume": Decimal(0), "open_interest": Decimal(0)})
    strikes = defaultdict(lambda: {"call_volume": Decimal(0), "put_volume": Decimal(0), "call_open_interest": Decimal(0), "put_open_interest": Decimal(0)})
    for r in records:
        exp = expirations[r["expiration"]]
        exp["contracts"] += 1
        exp[f"{r['side'].lower()}_contracts"] += 1
        strike = Decimal(r["strike"].replace(",", "").replace("$", ""))
        side = r["side"].lower()
        for metric in ("volume", "open_interest"):
            value = _number(r[metric])
            if value is not None:
                exp[metric] += value
                strikes[strike][f"{side}_{metric}"] += value
    def pcr(put_key, call_key):
        denominator = sums[call_key]
        return sums[put_key] / denominator if denominator else None
    def top(metric):
        sides = ("call", "put")
        out = {}
        for side in sides:
            field = f"{side}_{metric}"
            total = sums[field]
            ranked = sorted(((strike, value[field]) for strike, value in strikes.items()), key=lambda x: (-x[1], x[0]))
            out[side] = [{"strike": str(strike), "observed_quantity": str(amount), "share_percent": str(amount * 100 / total) if total else None} for strike, amount in ranked if amount > 0][:5]
        return out
    total_v = sums["call_volume"] + sums["put_volume"]
    total_oi = sums["call_open_interest"] + sums["put_open_interest"]
    volume_order = {date: rank for rank, (date, _) in enumerate(sorted(expirations.items(), key=lambda item: (-item[1]["volume"], item[0])), 1)}
    oi_order = {date: rank for rank, (date, _) in enumerate(sorted(expirations.items(), key=lambda item: (-item[1]["open_interest"], item[0])), 1)}
    exp_out = []
    for date, value in sorted(expirations.items()):
        exp_out.append({
            "expiration": date, "contract_rows": value["contracts"],
            "call_contract_rows": value["call_contracts"], "put_contract_rows": value["put_contracts"],
            "observed_volume": str(value["volume"]), "volume_share_percent": str(value["volume"] * 100 / total_v) if total_v else None,
            "observed_open_interest": str(value["open_interest"]), "open_interest_share_percent": str(value["open_interest"] * 100 / total_oi) if total_oi else None,
            "volume_contribution_rank": volume_order[date], "open_interest_contribution_rank": oi_order[date],
        })
    report = {
        "symbol": symbol, "schema_version": SCHEMA,
        "contracts": len(records), "call_contracts": len(call), "put_contracts": len(put),
        "expirations": len(expirations),
        "observed_totals": {key: str(value) for key, value in sums.items()},
        "missing_counts": missing,
        "coverage_percent": {key: str(value) if value is not None else None for key, value in coverage.items()},
        "volume_pcr": str(pcr("put_volume", "call_volume")) if pcr("put_volume", "call_volume") is not None else None,
        "open_interest_pcr": str(pcr("put_open_interest", "call_open_interest")) if pcr("put_open_interest", "call_open_interest") is not None else None,
        "top_5_volume": top("volume"), "top_5_open_interest": top("open_interest"),
        "expiration_contributions": exp_out,
        "market_session_date": "SESSION_DATE_UNAVAILABLE", "underlying_price": "PRICE_REFERENCE_UNAVAILABLE", "eod_status": "EOD_UNVERIFIED",
    }
    return report


def analyze_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != ANDROID_FIELDS:
            raise ValueError("ANDROID_CSV_HEADER_MISMATCH")
        rows = list(reader)
    if any(row["schema_version"] != SCHEMA for row in rows):
        raise ValueError("SCHEMA_VERSION_MISMATCH")
    return analyze_records(rows)


def write_reports(output: Path):
    reports = {}
    for symbol in ("NVDA", "QQQ", "SOXX"):
        source = output / f"NAVI_{symbol}_OPTIONS_PROVISIONAL.csv"
        if source.exists():
            reports[symbol] = analyze_csv(source)
    target = output / "independent-oracle.json"
    target.write_text(json.dumps(reports, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return reports


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("work11f-output"))
    args = parser.parse_args()
    print(json.dumps(write_reports(args.output), ensure_ascii=False, indent=2, sort_keys=True))
