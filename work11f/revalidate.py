"""One-pass, no-retry Nasdaq options-chain validation for WORK 11-F.

This reuses the repository's frozen client/parser. It never persists raw API
responses and always marks option-chain freshness/session date unverified.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import time
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from options_collector.client import BASE, NasdaqClient
from options_collector.parser import extract_root, parse_payload
from options_collector.quality import inspect_quality
from options_collector.registry import REGISTRY, get_symbol

SYMBOLS = ("SPY", "QQQ", "SOXX", "NVDA", "IWM", "IBIT", "AMD", "TSLA", "MSTR", "PLTR", "MU", "CRWV", "COIN", "MARA")
PRIORITY = ("NVDA", "QQQ", "SOXX")
SCHEMA = "navi-options-import/1.0.0"
ANDROID_FIELDS = (
    "schema_version", "underlying_symbol", "expiration", "strike", "side",
    "option_symbol", "contract_identifier", "root", "volume", "open_interest",
    "quote_timestamp", "source_asof_timestamp",
)
SOURCE_MISSING = {"", "--", "N/A", "NA", "NULL", "null"}
ET = ZoneInfo("America/New_York")


def iso_expiration(value: object) -> str:
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError("EXPIRATION_UNSUPPORTED")


def clean_source(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text in SOURCE_MISSING else text


def make_android_records(symbol: str, parsed) -> tuple[list[dict[str, str]], dict[str, int]]:
    """Expand paired Nasdaq strike rows to the app's one-contract-per-row CSV."""
    records: list[dict[str, str]] = []
    seen: dict[tuple[str, ...], tuple[str, ...]] = {}
    exact_duplicates = 0
    conflicts = 0
    for source in parsed.rows:
        expiration_value = source.get("_expiry_group") or source.get("expiryDate") or source.get("expirationDate")
        expiration = iso_expiration(expiration_value)
        strike = clean_source(source.get("strikePrice") if source.get("strikePrice") is not None else source.get("strike"))
        if not strike:
            raise ValueError("STRIKE_UNAVAILABLE")
        try:
            if not Decimal(strike.replace(",", "").replace("$", "")).is_finite() or Decimal(strike.replace(",", "").replace("$", "")) <= 0:
                raise ValueError("STRIKE_INVALID")
        except InvalidOperation as exc:
            raise ValueError("STRIKE_INVALID") from exc

        for side, option_key, volume_key, oi_key in (
            ("CALL", "c_Option", "c_Volume", "c_Openinterest"),
            ("PUT", "p_Option", "p_Volume", "p_Openinterest"),
        ):
            raw_option = clean_source(source.get(option_key))
            side_root = extract_root({option_key: raw_option}) if raw_option else None
            if not side_root:
                side_root = source.get("_root")
            root = clean_source(side_root)
            record = {
                "schema_version": SCHEMA,
                "underlying_symbol": symbol,
                "expiration": expiration,
                "strike": strike,
                "side": side,
                "option_symbol": raw_option,
                "contract_identifier": raw_option,
                "root": root,
                "volume": clean_source(source.get(volume_key)),
                "open_interest": clean_source(source.get(oi_key)),
                # Nasdaq's current chain payload has no verified chain as-of time.
                "quote_timestamp": "",
                "source_asof_timestamp": "",
            }
            key = (symbol, root, expiration, strike, side)
            signature = tuple(record[field] for field in ANDROID_FIELDS)
            if key in seen:
                if seen[key] == signature:
                    exact_duplicates += 1
                    continue
                conflicts += 1
                raise ValueError("CONFLICTING_DUPLICATE_CONTRACT_KEY")
            seen[key] = signature
            records.append(record)
    return records, {"exact_duplicate_contract_rows_removed": exact_duplicates, "conflicting_duplicate_contract_keys": conflicts}


def android_contract_check(symbol: str, records: list[dict[str, str]]) -> dict[str, object]:
    issues: list[str] = []
    if not records:
        issues.append("NO_CONTRACT_ROWS")
    if len(records) > 100_000:
        issues.append("ANDROID_CONTRACT_LIMIT_EXCEEDED")
    if len({r["underlying_symbol"] for r in records}) > 1 or any(r["underlying_symbol"] != symbol for r in records):
        issues.append("TICKER_MISMATCH")
    root_pattern = re.compile(re.escape(symbol) + r"(?:[A-Z0-9]{1,3})?")
    if any(not r["root"] or not root_pattern.fullmatch(r["root"].upper()) for r in records):
        issues.append("CONTRACT_ROOT_MISMATCH_OR_UNAVAILABLE")
    if any(r["schema_version"] != SCHEMA for r in records):
        issues.append("SCHEMA_VERSION_MISMATCH")
    if any(r["side"] not in {"CALL", "PUT"} for r in records):
        issues.append("SIDE_INVALID")
    if any(not re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["expiration"]) for r in records):
        issues.append("EXPIRATION_FORMAT_INVALID")
    for row in records:
        for field in ("strike", "volume", "open_interest"):
            if row[field] == "":
                continue
            try:
                value = Decimal(row[field].replace(",", "").replace("$", ""))
                if not value.is_finite() or (field != "strike" and value < 0) or (field == "strike" and value <= 0):
                    issues.append(f"NUMERIC_INVALID:{field}")
                    break
            except InvalidOperation:
                issues.append(f"NUMERIC_INVALID:{field}")
                break
    if len(json.dumps(records, ensure_ascii=False).encode("utf-8")) > 10 * 1024 * 1024:
        issues.append("ANDROID_FILE_SIZE_LIMIT_EXCEEDED")
    return {"compatible": not issues, "issues": sorted(set(issues)), "schema_version": SCHEMA, "csv_contract_rows": len(records)}


def write_android_csv(path: Path, records: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ANDROID_FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
    if path.stat().st_size > 10 * 1024 * 1024:
        path.unlink(missing_ok=True)
        raise ValueError("ANDROID_FILE_SIZE_LIMIT_EXCEEDED")


def run(output: Path, delay_seconds: float = 2.0) -> dict[str, object]:
    output.mkdir(parents=True, exist_ok=True)
    client = NasdaqClient(timeout=30)
    matrix: list[dict[str, object]] = []
    for index, symbol in enumerate(SYMBOLS):
        if symbol not in REGISTRY:
            matrix.append({"symbol": symbol, "validation_status": "NOT_EXECUTED", "reason": "SYMBOL_NOT_REGISTERED"})
            continue
        item = get_symbol(symbol)
        collected_utc = datetime.now(timezone.utc).isoformat()
        try:
            result = client.fetch_once(symbol)  # Exactly one request; no retry or redirect.
        except Exception as exc:
            row = {
                "symbol": symbol, "assetclass": item.assetclass,
                "provider": "Nasdaq quote option-chain endpoint",
                "requested_endpoint": BASE.format(symbol=symbol, assetclass=item.assetclass),
                "http_status": None, "api_rcode": None, "request_attempts": 1,
                "collected_at_utc": collected_utc,
                "collected_at_et": datetime.fromisoformat(collected_utc).astimezone(ET).isoformat(),
                "market_session_date": "SESSION_DATE_UNAVAILABLE",
                "option_chain_asof_timestamp": "UNAVAILABLE", "eod_status": "EOD_UNVERIFIED",
                "error_type": type(exc).__name__, "validation_status": "API_FAILED",
                "pagination_complete": False, "reason": "CLIENT_EXCEPTION",
            }
            matrix.append(row)
            if index + 1 < len(SYMBOLS) and delay_seconds > 0:
                time.sleep(delay_seconds)
            continue
        row: dict[str, object] = {
            "symbol": symbol,
            "assetclass": item.assetclass,
            "provider": "Nasdaq quote option-chain endpoint",
            "requested_endpoint": BASE.format(symbol=symbol, assetclass=item.assetclass),
            "http_status": result.http_status,
            "api_rcode": result.api_rcode,
            "request_attempts": 1,
            "collected_at_utc": collected_utc,
            "collected_at_et": datetime.fromisoformat(collected_utc).astimezone(ET).isoformat(),
            "market_session_date": "SESSION_DATE_UNAVAILABLE",
            "option_chain_asof_timestamp": "UNAVAILABLE",
            "eod_status": "EOD_UNVERIFIED",
            "error_type": result.error_type,
        }
        if result.http_status != 200 or result.api_rcode != 200 or result.body is None:
            row.update({"validation_status": "API_FAILED", "pagination_complete": False, "reason": result.error_type or "HTTP_OR_API_STATUS_FAILURE"})
            matrix.append(row)
        else:
            row["response_bytes"] = len(result.body)
            row["response_sha256"] = hashlib.sha256(result.body).hexdigest()
            try:
                parsed = parse_payload(result.body, item)
                quality = inspect_quality(parsed, result.body, result.http_status, result.api_rcode, collected_utc)
                data = json.loads(result.body.decode("utf-8")).get("data") or {}
                response_symbol = data.get("symbol")
                records, duplicate_info = make_android_records(symbol, parsed)
                android_check = android_contract_check(symbol, records)
                api_status = "API_VERIFIED" if parsed.schema_ok and quality.get("total_record_matches") is True else "API_PARTIAL"
                pair_rows = len(parsed.rows)
                expiry_set = sorted({record["expiration"] for record in records})
                root_counts = Counter(record["root"] or "ROOT_UNAVAILABLE" for record in records)
                field_coverage = {
                    name: round(100 * (1 - value["missing_count"] / pair_rows), 4) if pair_rows else None
                    for name, value in quality["volume_oi"].items()
                }
                if response_symbol and str(response_symbol).lstrip("$").upper() != symbol:
                    api_status = "API_PARTIAL"
                    android_check["compatible"] = False
                    android_check["issues"] = sorted(set(android_check["issues"]) | {"RESPONSE_SYMBOL_MISMATCH"})
                if not android_check["compatible"]:
                    api_status = "API_PARTIAL"
                row.update({
                    "validation_status": api_status,
                    "response_valid": True,
                    "response_symbol": response_symbol,
                    "api_pair_rows": pair_rows,
                    "call_contract_rows": sum(record["side"] == "CALL" for record in records),
                    "put_contract_rows": sum(record["side"] == "PUT" for record in records),
                    "total_contract_rows": len(records),
                    "expiration_count": len(expiry_set),
                    "expirations": expiry_set,
                    "reported_total_record": parsed.total_record,
                    "pagination_complete": quality.get("total_record_matches") is True,
                    "parser_issues": parsed.issues,
                    "root_counts": dict(root_counts),
                    "missing_volume_call": quality["volume_oi"]["c_Volume"]["missing_count"],
                    "missing_volume_put": quality["volume_oi"]["p_Volume"]["missing_count"],
                    "missing_oi_call": quality["volume_oi"]["c_Openinterest"]["missing_count"],
                    "missing_oi_put": quality["volume_oi"]["p_Openinterest"]["missing_count"],
                    "field_quality": quality["volume_oi"],
                    "field_coverage_percent": field_coverage,
                    "partial_reasons": sorted(set(parsed.issues + android_check["issues"])),
                    "duplicate_audit": duplicate_info,
                    "android_csv_contract": android_check,
                    "data_quality": "QUALITY_LIMITED" if any(quality["volume_oi"][f]["missing_count"] for f in quality["volume_oi"]) else "COMPLETE_OBSERVED_FIELDS",
                })
                if symbol in PRIORITY and api_status == "API_VERIFIED" and android_check["compatible"]:
                    csv_path = output / f"{symbol}_options_chain.csv"
                    write_android_csv(csv_path, records)
                    csv_bytes = csv_path.read_bytes()
                    row["csv_file"] = csv_path.name
                    row["csv_bytes"] = len(csv_bytes)
                    row["csv_sha256"] = hashlib.sha256(csv_bytes).hexdigest()
                matrix.append(row)
            except Exception as exc:
                # Error type/code only; never print or persist raw response content.
                row.update({"validation_status": "API_PARTIAL", "response_valid": True, "pagination_complete": False, "reason": str(exc)[:80]})
                matrix.append(row)
        if index + 1 < len(SYMBOLS) and delay_seconds > 0:
            time.sleep(delay_seconds)

    results = {
        "collector_source_commit": "42b75561985e7bb66ab582c62904768ea24f3b56",
        "provider": "Nasdaq quote option-chain endpoint",
        "endpoint_template": BASE,
        "authentication": "unauthenticated public endpoint; no secrets used",
        "symbols_requested": list(SYMBOLS),
        "request_policy": "one sequential request per symbol; no retries; no redirects; 2s default spacing",
        "rate_limit_note": "provider limit not declared in source; 429 is recorded and not retried",
        "collection_started_at_utc": matrix[0].get("collected_at_utc") if matrix else None,
        "market_session_date": "SESSION_DATE_UNAVAILABLE",
        "option_chain_asof_timestamp": "UNAVAILABLE",
        "eod_status": "EOD_UNVERIFIED",
        "results": matrix,
        "priority_csv_ready": {symbol: (output / f"{symbol}_options_chain.csv").exists() for symbol in PRIORITY},
    }
    (output / "api-validation-matrix.json").write_text(json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("work11f-output"))
    parser.add_argument("--delay-seconds", type=float, default=2.0)
    args = parser.parse_args()
    result = run(args.output, args.delay_seconds)
    print(json.dumps({"provider": result["provider"], "symbols_requested": len(SYMBOLS), "statuses": {x["symbol"]: x.get("validation_status", "NOT_EXECUTED") for x in result["results"]}, "priority_csv_ready": result["priority_csv_ready"]}, indent=2))


if __name__ == "__main__":
    main()
