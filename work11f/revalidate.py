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

SYMBOLS = ("NVDA", "QQQ", "SOXX")
PRIORITY = SYMBOLS
SCHEMA = "navi-options-import/1.0.0"
ANDROID_FIELDS = (
    "schema_version", "underlying_symbol", "expiration", "strike", "side",
    "option_symbol", "contract_identifier", "root", "volume", "open_interest",
    "quote_timestamp", "source_asof_timestamp",
)
SOURCE_MISSING = {"", "--", "N/A", "NA", "NULL", "null"}
ET = ZoneInfo("America/New_York")
QUALITY_FIELDS = ("c_Volume", "p_Volume", "c_Openinterest", "p_Openinterest")
OSI_ID = re.compile(r"^([A-Z0-9.]{1,6})(\d{6})([CP])(\d{8})$", re.IGNORECASE)
ROUTE_ID = re.compile(r"^([A-Z0-9.]{1,12})-*(\d{6})([CP])(\d{8})$", re.IGNORECASE)


def _verify_osi_identity(value: str, *, side: str, expiration: str, strike: str, root: str) -> None:
    compact = re.sub(r"\s+", "", value).upper()
    match = OSI_ID.fullmatch(compact)
    if not match:
        return  # Preserve provider identifiers that are not OCC-encoded.
    expected_date = datetime.strptime(expiration, "%Y-%m-%d").strftime("%y%m%d")
    encoded_strike = Decimal(match.group(4)) / Decimal(1000)
    if (match.group(1) != root.upper() or match.group(2) != expected_date or
            match.group(3) != side[0] or encoded_strike != Decimal(strike.replace(",", "").replace("$", ""))):
        raise ValueError(f"CONTRACT_IDENTITY_COMPONENT_MISMATCH:{side}")


def _route_identifier(source: dict, *, symbol: str, side: str, expiration: str, strike: str) -> tuple[str, str] | None:
    """Use a source-provided Nasdaq route slug only when all encoded parts agree."""
    url = source.get("drillDownURL")
    if not isinstance(url, str):
        return None
    slug = url.rstrip("/").split("/")[-1]
    match = ROUTE_ID.fullmatch(slug.upper())
    if not match:
        return None
    route_root, route_date, route_side, route_strike = match.groups()
    expected_date = datetime.strptime(expiration, "%Y-%m-%d").strftime("%y%m%d")
    encoded_strike = Decimal(route_strike) / Decimal(1000)
    parser_root = clean_source(source.get("_root")).upper()
    if (route_root != symbol.upper() and not re.fullmatch(re.escape(symbol.upper()) + r"[A-Z0-9]{1,2}", route_root)):
        return None
    if parser_root and parser_root != route_root:
        return None
    if route_date != expected_date or route_side != side[0] or encoded_strike != Decimal(strike.replace(",", "").replace("$", "")):
        return None
    return slug, route_root


def read_quality_schema(quality: object, contract_count: int) -> dict[str, object]:
    """Validate and adapt the WORK 04-R quality object without guessing defaults."""
    if not isinstance(quality, dict):
        raise ValueError("QUALITY_SCHEMA_MISMATCH:root")
    integrity = quality.get("parser_integrity")
    if not isinstance(integrity, dict):
        raise ValueError("QUALITY_SCHEMA_MISMATCH:parser_integrity")
    scope_match = integrity.get("totalRecord_matches_expected_scope")
    if scope_match is not None and type(scope_match) is not bool:
        raise ValueError("QUALITY_SCHEMA_MISMATCH:totalRecord_matches_expected_scope")
    fields = quality.get("volume_oi")
    if not isinstance(fields, dict):
        raise ValueError("QUALITY_SCHEMA_MISMATCH:volume_oi")
    adapted: dict[str, object] = {}
    for name in QUALITY_FIELDS:
        metric = fields.get(name)
        if not isinstance(metric, dict):
            raise ValueError(f"QUALITY_SCHEMA_MISMATCH:volume_oi.{name}")
        count = metric.get("contract_count")
        missing = metric.get("missing_or_unobserved_count")
        rate = metric.get("observation_rate")
        if isinstance(count, bool) or not isinstance(count, int) or count != contract_count:
            raise ValueError(f"QUALITY_SCHEMA_MISMATCH:volume_oi.{name}.contract_count")
        if isinstance(missing, bool) or not isinstance(missing, int) or not 0 <= missing <= contract_count:
            raise ValueError(f"QUALITY_SCHEMA_MISMATCH:volume_oi.{name}.missing_or_unobserved_count")
        if rate is not None and (isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0 <= rate <= 1):
            raise ValueError(f"QUALITY_SCHEMA_MISMATCH:volume_oi.{name}.observation_rate")
        if rate is not None and abs(rate - ((contract_count - missing) / contract_count if contract_count else 0.0)) > 1e-12:
            raise ValueError(f"QUALITY_SCHEMA_MISMATCH:volume_oi.{name}.observation_rate_inconsistent")
        adapted[name] = {"contract_count": count, "missing_or_unobserved_count": missing,
                         "observation_rate": rate, "observed_count": count - missing}
    return {"parser_integrity": integrity, "totalRecord_matches_expected_scope": scope_match,
            "volume_oi": adapted}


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
    provider_route_identifiers = 0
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
            route_identity = None
            if not raw_option:
                route_identity = _route_identifier(source, symbol=symbol, side=side, expiration=expiration, strike=strike)
                if route_identity is None:
                    raise ValueError(f"CONTRACT_IDENTITY_UNAVAILABLE:{side}")
                provider_route_identifiers += 1
            side_root = extract_root({option_key: raw_option}) if raw_option else route_identity[1]
            if not side_root: side_root = source.get("_root")
            root = clean_source(side_root)
            if raw_option:
                _verify_osi_identity(raw_option, side=side, expiration=expiration, strike=strike, root=root)
            identifier = raw_option or route_identity[0]
            record = {
                "schema_version": SCHEMA,
                "underlying_symbol": symbol,
                "expiration": expiration,
                "strike": strike,
                "side": side,
                "option_symbol": raw_option,
                "contract_identifier": identifier,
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
    return records, {"exact_duplicate_contract_rows_removed": exact_duplicates, "conflicting_duplicate_contract_keys": conflicts,
                     "provider_route_identifiers_used": provider_route_identifiers}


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
        request_started = datetime.now(timezone.utc)
        collected_utc = request_started.isoformat()
        try:
            result = client.fetch_once(symbol)  # Exactly one request; no retry or redirect.
        except Exception as exc:
            row = {
                "symbol": symbol, "assetclass": item.assetclass,
                "provider": "Nasdaq quote option-chain endpoint",
                "requested_endpoint": BASE.format(symbol=symbol, assetclass=item.assetclass),
                "http_status": None, "api_rcode": None, "request_attempts": 1,
                "request_started_at_utc": collected_utc,
                "request_completed_at_utc": datetime.now(timezone.utc).isoformat(),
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
        request_completed = datetime.now(timezone.utc)
        collected_utc = request_completed.isoformat()
        row: dict[str, object] = {
            "symbol": symbol,
            "assetclass": item.assetclass,
            "provider": "Nasdaq quote option-chain endpoint",
            "requested_endpoint": BASE.format(symbol=symbol, assetclass=item.assetclass),
            "http_status": result.http_status,
            "api_rcode": result.api_rcode,
            "request_attempts": 1,
            "request_started_at_utc": request_started.isoformat(),
            "request_completed_at_utc": request_completed.isoformat(),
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
                quality_view = read_quality_schema(quality, len(parsed.rows))
                scope_match = quality_view["totalRecord_matches_expected_scope"]
                api_status = "API_VERIFIED" if parsed.schema_ok and scope_match is True else "API_PARTIAL"
                pair_rows = len(parsed.rows)
                expiry_set = sorted({record["expiration"] for record in records})
                root_counts = Counter(record["root"] or "ROOT_UNAVAILABLE" for record in records)
                field_coverage = {
                    name: round(100 * value["observation_rate"], 4) if value["observation_rate"] is not None else None
                    for name, value in quality_view["volume_oi"].items()
                }
                if not response_symbol or str(response_symbol).lstrip("$").upper() != symbol:
                    api_status = "API_PARTIAL"
                    android_check["compatible"] = False
                    android_check["issues"] = sorted(set(android_check["issues"]) | {"RESPONSE_SYMBOL_MISMATCH_OR_UNAVAILABLE"})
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
                    "response_option_chain_timestamp": parsed.option_chain_timestamp or "UNAVAILABLE",
                    "response_scope_count_match": scope_match,
                    "pagination_complete": "UNVERIFIED_NO_PAGINATION_METADATA",
                    "parser_issues": parsed.issues,
                    "root_counts": dict(root_counts),
                    "missing_volume_call": quality_view["volume_oi"]["c_Volume"]["missing_or_unobserved_count"],
                    "missing_volume_put": quality_view["volume_oi"]["p_Volume"]["missing_or_unobserved_count"],
                    "missing_oi_call": quality_view["volume_oi"]["c_Openinterest"]["missing_or_unobserved_count"],
                    "missing_oi_put": quality_view["volume_oi"]["p_Openinterest"]["missing_or_unobserved_count"],
                    "field_quality": quality_view["volume_oi"],
                    "field_coverage_percent": field_coverage,
                    "partial_reasons": sorted(set(parsed.issues + android_check["issues"])),
                    "duplicate_audit": duplicate_info,
                    "android_csv_contract": android_check,
                    "data_quality": "QUALITY_LIMITED" if any(quality_view["volume_oi"][f]["missing_or_unobserved_count"] for f in QUALITY_FIELDS) else "COMPLETE_OBSERVED_FIELDS",
                    "quality_source_fields": {"missing": "missing_or_unobserved_count", "coverage": "observation_rate", "scope_match": "parser_integrity.totalRecord_matches_expected_scope"},
                })
                if symbol in PRIORITY and api_status == "API_VERIFIED" and android_check["compatible"]:
                    csv_path = output / f"NAVI_{symbol}_OPTIONS_PROVISIONAL.csv"
                    write_android_csv(csv_path, records)
                    csv_bytes = csv_path.read_bytes()
                    row["csv_file"] = csv_path.name
                    row["csv_bytes"] = len(csv_bytes)
                    row["csv_sha256"] = hashlib.sha256(csv_bytes).hexdigest()
                matrix.append(row)
            except (ValueError, KeyError, TypeError) as exc:
                # Only explicit conversion/schema failures are categorized; raw payloads are never logged.
                reason = str(exc)
                if not re.fullmatch(r"[A-Z0-9_:.-]{1,120}", reason):
                    reason = "CONVERSION_SCHEMA_FAILURE"
                row.update({"validation_status": "API_PARTIAL", "response_valid": True,
                            "pagination_complete": "UNVERIFIED_NO_PAGINATION_METADATA", "reason": reason})
                matrix.append(row)
        if index + 1 < len(SYMBOLS) and delay_seconds > 0:
            time.sleep(delay_seconds)

    results = {
        "collector_source_commit": "42b75561985e7bb66ab582c62904768ea24f3b56",
        "provider": "Nasdaq quote option-chain endpoint",
        "endpoint_template": BASE,
        "authentication": "unauthenticated public endpoint; no secrets used",
        "symbols_requested": list(SYMBOLS),
        "request_policy": "one sequential request per target symbol; no retries; no redirects; 2s default spacing",
        "rate_limit_note": "provider limit not declared in source; 429 is recorded and not retried",
        "collection_started_at_utc": matrix[0].get("collected_at_utc") if matrix else None,
        "market_session_date": "SESSION_DATE_UNAVAILABLE",
        "option_chain_asof_timestamp": "UNAVAILABLE",
        "eod_status": "EOD_UNVERIFIED",
        "results": matrix,
        "priority_csv_ready": {symbol: (output / f"NAVI_{symbol}_OPTIONS_PROVISIONAL.csv").exists() for symbol in PRIORITY},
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
