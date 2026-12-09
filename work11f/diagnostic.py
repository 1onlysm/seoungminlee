"""Bounded schema capture. Live response bytes are inspected in memory only."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from options_collector.client import BASE, NasdaqClient
from options_collector.parser import parse_payload
from options_collector.registry import get_symbol
from .revalidate import android_contract_check, make_android_records, write_android_csv

SOURCE_COMMIT = "39a223b8ce1437b7d4a813faed87dd96c3bda446"
LIVE_OUTPUT_NAME = "WORK11F_HF03_NVDA_LIVE_SCHEMA_DIAGNOSTIC.json"
FIXTURE_OUTPUT_NAME = "WORK11F_HF03_FIXTURE_SCHEMA_DIAGNOSTIC.json"
MAX_NODES = 50_000
MAX_DEPTH = 10
SAFE_KEY = re.compile(r"[^A-Za-z0-9_.-]+")
ROUTE = re.compile(r"([A-Z0-9.]{1,12})-*(\d{6})([CP])(\d{8})$", re.I)
OSI = re.compile(r"(?:^|\s)([A-Z0-9.]{1,12})\s*-*(\d{6})([CP])(\d{8})$", re.I)
IDENTITY_KEYS = {"contractsymbol", "contract_symbol", "optionsymbol", "option_symbol", "symbol",
                 "contractid", "contract_id", "instrumentid", "instrument_id", "c_option", "p_option",
                 "call_option", "put_option", "drilldownurl"}
EXPIRATION_KEYS = {"expiration", "expirationdate", "expiry", "expirydate", "expirygroup"}
STRIKE_KEYS = {"strike", "strikeprice"}
ROOT_KEYS = {"root", "underlying", "underlyingsymbol", "root_symbol", "rootSymbol"}
SESSION_KEYS = {"sessiondate", "marketsessiondate", "tradedate", "asofdate"}
EOD_KEYS = {"eod", "eodverified", "eodstatus", "endofday", "endofdayverified"}
TIME_KEYS = {"timestamp", "asof", "as_of", "updatedat", "updated_at", "lastupdated", "last_updated"}
PAGE_KEYS = {"totalrecord", "total_records", "page", "pageindex", "offset", "limit", "nextpage", "hasmore", "pagination"}


def _kind(value: Any) -> str:
    if value is None: return "null"
    if isinstance(value, bool): return "boolean"
    if isinstance(value, dict): return "object"
    if isinstance(value, list): return "array"
    if isinstance(value, (int, float)): return "number"
    if isinstance(value, str): return "string"
    return "other"


def _safe_key(value: Any) -> str:
    return SAFE_KEY.sub("_", str(value))[:96]


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9_]", "", value.lower())


def _walk(root: Any):
    stack = [(root, "$", 0)]
    visited = 0
    while stack and visited < MAX_NODES:
        node, path, depth = stack.pop()
        visited += 1
        if depth >= MAX_DEPTH:
            continue
        if isinstance(node, dict):
            for key, value in reversed(list(node.items())):
                key = _safe_key(key)
                child_path = f"{path}.{key}"
                yield child_path, key, value
                if isinstance(value, (dict, list)):
                    stack.append((value, child_path, depth + 1))
        elif isinstance(node, list):
            for index, value in reversed(list(enumerate(node[:5000]))):
                child_path = f"{path}[{index}]"
                if isinstance(value, (dict, list)):
                    stack.append((value, child_path, depth + 1))


def _side(path: str, key: str, value: Any) -> str | None:
    k, p = _norm(key), path.lower()
    if k.startswith(("c_", "call")) or ".call." in p or "calls" in p: return "CALL"
    if k.startswith(("p_", "put")) or ".put." in p or "puts" in p: return "PUT"
    if k == "drilldownurl" and isinstance(value, str):
        match = ROUTE.search(value.rstrip("/").split("/")[-1].upper())
        if match: return "CALL" if match.group(3).upper() == "C" else "PUT"
    return None


def _identifier_sample(key: str, value: Any) -> str | None:
    if not isinstance(value, str): return None
    if _norm(key) not in {_norm(x) for x in IDENTITY_KEYS}: return None
    candidate = value.strip().rstrip("/").split("/")[-1]
    if ROUTE.search(candidate.upper()) or OSI.search(candidate.upper()):
        return candidate[:80]
    return None


def _safe_error(error: BaseException | str | None) -> str | None:
    if error is None: return None
    message = str(error)
    if re.fullmatch(r"[A-Z0-9_:.-]{1,120}", message): return message
    value = type(error).__name__ if isinstance(error, BaseException) else message
    return value if re.fullmatch(r"[A-Za-z][A-Za-z0-9_:.-]{0,80}", value) else "UNCLASSIFIED_ERROR"


def _empty_report(origin: str, *, http_status=None, api_rcode=None, started=None, completed=None, error_type=None):
    return {
        "report_name": LIVE_OUTPUT_NAME if origin == "LIVE_RESPONSE_DERIVED" else FIXTURE_OUTPUT_NAME,
        "evidence_source": origin,
        "source_repository_commit": SOURCE_COMMIT,
        "symbol_requested": "NVDA",
        "provider": "Nasdaq quote option-chain endpoint",
        "endpoint_template": BASE,
        "diagnostic_timestamp_utc": completed or datetime.now(timezone.utc).isoformat(),
        "request_started_utc": started,
        "request_completed_utc": completed,
        "request_attempts": 1 if origin == "LIVE_RESPONSE_DERIVED" else 0,
        "live_request_attempted": origin == "LIVE_RESPONSE_DERIVED",
        "http_status": http_status,
        "api_rcode": api_rcode,
        "response_parse_status": "NOT_RUN",
        "response_ticker_status": "UNKNOWN",
        "response_key_paths": [],
        "contract_array_location": None,
        "call_put_structure": {"call_option": {"path": "$.data.table.rows[*].c_Option", "present_count": None, "missing_or_empty_count": None, "types": {}},
                                "put_option": {"path": "$.data.table.rows[*].p_Option", "present_count": None, "missing_or_empty_count": None, "types": {}},
                                "drilldownurl": {"path": "$.data.table.rows[*].drillDownURL", "present_count": None, "types": {}, "route_count_by_side": {"CALL": 0, "PUT": 0}}},
        "identity_field_paths": [], "identity_examples": {"CALL": [], "PUT": []},
        "expiration_field_paths": [], "strike_field_paths": [], "root_ticker_field_paths": [],
        "session_date_field_paths": [], "eod_metadata_field_paths": [], "timestamp_field_paths": [],
        "pagination_field_paths": [],
        "pagination_verdict": "UNVERIFIED_NO_PAGINATION_COMPLETENESS_EVIDENCE",
        "session_date_verdict": "SESSION_DATE_UNAVAILABLE",
        "eod_verdict": "EOD_UNVERIFIED",
        "parser_result": "NOT_RUN", "parser_error_category": None,
        "conversion_result": "NOT_RUN", "conversion_error_category": None,
        "contract_counts": {"source_row_objects": None, "contract_like_rows": None, "converted_rows": None},
        "redaction": {"raw_response_saved": False, "headers_or_credentials_saved": False,
                      "arbitrary_market_values_saved": False, "unrelated_field_values_saved": False,
                      "identifier_examples_limit_per_side": 2},
        "transport_error_type": _safe_error(error_type),
    }


def build_schema_report(body: bytes | None, *, evidence_source: str, http_status=None, api_rcode=None,
                        request_started_utc=None, request_completed_utc=None, error_type=None) -> dict[str, Any]:
    report = _empty_report(evidence_source, http_status=http_status, api_rcode=api_rcode,
                           started=request_started_utc, completed=request_completed_utc, error_type=error_type)
    if body is None:
        report["response_parse_status"] = "NO_BODY"
        report["parser_result"] = "BLOCKED_NO_BODY"
        return report
    try:
        root = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        report["response_parse_status"] = "INVALID_JSON"
        report["parser_result"] = "REJECTED"
        report["parser_error_category"] = "INVALID_JSON"
        return report
    if not isinstance(root, dict):
        report["response_parse_status"] = "ROOT_NOT_OBJECT"
        report["parser_result"] = "REJECTED"
        report["parser_error_category"] = "ROOT_NOT_OBJECT"
        return report
    report["response_parse_status"] = "VALID_JSON"
    report["response_key_paths"] = sorted(f"$.{_safe_key(k)}" for k in root)
    data = root.get("data") if isinstance(root.get("data"), dict) else {}
    table = data.get("table") if isinstance(data.get("table"), dict) else {}
    rows = table.get("rows") if isinstance(table.get("rows"), list) else None
    response_ticker = data.get("symbol") or data.get("underlyingSymbol") or root.get("symbol")
    if isinstance(response_ticker, str) and response_ticker.strip():
        report["response_ticker_status"] = "MATCH_NVDA" if response_ticker.strip().lstrip("$").upper() == "NVDA" else "MISMATCH"
    elif response_ticker is not None:
        report["response_ticker_status"] = "PRESENT_NONSTRING"
    else:
        report["response_ticker_status"] = "MISSING"
    if rows is not None:
        report["contract_array_location"] = "$.data.table.rows"
        objects = [row for row in rows if isinstance(row, dict)]
        contract_rows = [row for row in objects if row.get("strike") not in (None, "", "--") or row.get("strikePrice") not in (None, "", "--")]
        report["contract_counts"].update({"source_row_objects": len(objects), "contract_like_rows": len(contract_rows)})
        for key in ("c_Option", "p_Option"):
            target = "call_option" if key == "c_Option" else "put_option"
            vals = [row.get(key) for row in contract_rows]
            report["call_put_structure"][target].update({
                "present_count": sum(key in row for row in contract_rows),
                "missing_or_empty_count": sum(value is None or str(value).strip() in ("", "--") for value in vals),
                "types": {kind: sum(_kind(v) == kind for v in vals) for kind in sorted({_kind(v) for v in vals})}
            })
        urls = [row.get("drillDownURL") for row in contract_rows]
        route_counts = {"CALL": 0, "PUT": 0}
        for value in urls:
            route = ROUTE.search(str(value).rstrip("/").split("/")[-1].upper()) if isinstance(value, str) else None
            if route: route_counts["CALL" if route.group(3).upper() == "C" else "PUT"] += 1
        report["call_put_structure"]["drilldownurl"].update({
            "present_count": sum("drillDownURL" in row for row in contract_rows),
            "types": {kind: sum(_kind(v) == kind for v in urls) for kind in sorted({_kind(v) for v in urls})},
            "route_count_by_side": route_counts,
        })
    candidates: dict[str, dict[str, Any]] = {}
    examples = {"CALL": [], "PUT": []}
    for path, key, value in _walk(root):
        norm = _norm(key)
        templated = re.sub(r"\[\d+\]", "[*]", path)
        side = _side(path, key, value)
        if norm in {_norm(x) for x in IDENTITY_KEYS}:
            item = candidates.setdefault(templated, {"path": templated, "types": {}, "present_count": 0, "side": side or "UNCLASSIFIED"})
            kind = _kind(value); item["types"][kind] = item["types"].get(kind, 0) + 1; item["present_count"] += 1
            sample = _identifier_sample(key, value)
            if sample and side in examples and len(examples[side]) < 2:
                examples[side].append({"path": path, "value": sample, "type": kind})
        item = {"path": templated, "type": _kind(value)}
        if norm in {_norm(x) for x in EXPIRATION_KEYS}: report["expiration_field_paths"].append(item)
        if norm in {_norm(x) for x in STRIKE_KEYS}: report["strike_field_paths"].append(item)
        if norm in {_norm(x) for x in ROOT_KEYS}: report["root_ticker_field_paths"].append(item)
        if norm in {_norm(x) for x in SESSION_KEYS}: report["session_date_field_paths"].append(item)
        if norm in {_norm(x) for x in EOD_KEYS}: report["eod_metadata_field_paths"].append(item)
        if norm in {_norm(x) for x in TIME_KEYS}: report["timestamp_field_paths"].append(item)
        if norm in {_norm(x) for x in PAGE_KEYS}: report["pagination_field_paths"].append(item)
    report["identity_field_paths"] = sorted(candidates.values(), key=lambda x: x["path"])
    report["identity_examples"] = examples
    for key in ("expiration_field_paths", "strike_field_paths", "root_ticker_field_paths", "session_date_field_paths", "eod_metadata_field_paths", "timestamp_field_paths", "pagination_field_paths"):
        unique = {(item["path"], item["type"]): item for item in report[key]}
        report[key] = sorted(unique.values(), key=lambda x: x["path"])
    report["pagination_verdict"] = "PAGINATION_METADATA_PRESENT_BUT_COMPLETENESS_UNVERIFIED" if report["pagination_field_paths"] else "UNVERIFIED_NO_PAGINATION_COMPLETENESS_EVIDENCE"
    if report["session_date_field_paths"]:
        report["session_date_verdict"] = "SESSION_METADATA_PRESENT_UNVERIFIED"
    if report["eod_metadata_field_paths"]:
        report["eod_verdict"] = "EOD_METADATA_PRESENT_UNVERIFIED"
    return report


def _validate_sanitized(report: dict[str, Any]) -> None:
    if report.get("evidence_source") not in {"SOURCE_DERIVED", "FIXTURE_DERIVED", "LIVE_RESPONSE_DERIVED"}:
        raise ValueError("DIAGNOSTIC_SOURCE_INVALID")
    if report.get("redaction", {}).get("raw_response_saved") is not False:
        raise ValueError("DIAGNOSTIC_RAW_BODY_FLAG_INVALID")
    encoded = json.dumps(report, ensure_ascii=False, sort_keys=True)
    forbidden_names = ("authorization", "access_token", "session_cookie", "cookie_header", "api_key")
    lowered = encoded.lower()
    if any(name in lowered for name in forbidden_names):
        raise ValueError("DIAGNOSTIC_SENSITIVE_FIELD_PRESENT")


def atomic_write_report(path: Path, report: dict[str, Any]) -> None:
    """Validate, fsync and atomically finalize a sanitized report."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _validate_sanitized(report)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n"); stream.flush(); os.fsync(stream.fileno())
        with open(temp_name, "r", encoding="utf-8") as stream:
            reread = json.load(stream)
        _validate_sanitized(reread)
        os.replace(temp_name, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try: os.fsync(dir_fd)
        finally: os.close(dir_fd)
        if not path.is_file() or path.stat().st_size <= 0:
            raise ValueError("DIAGNOSTIC_FINAL_FILE_MISSING")
        with path.open("r", encoding="utf-8") as stream: json.load(stream)
    finally:
        if os.path.exists(temp_name): os.unlink(temp_name)


def _default_converter(parsed):
    return make_android_records("NVDA", parsed)


def capture_then_convert(body: bytes | None, output: Path, *, evidence_source: str,
                         http_status=None, api_rcode=None, started=None, completed=None,
                         transport_error=None, converter: Callable | None = None,
                         request_attempts: int = 0, report_name: str | None = None,
                         live_request_attempted: bool = False) -> dict[str, Any]:
    """Persist diagnostics before any parser/converter work that can fail."""
    name = report_name or (LIVE_OUTPUT_NAME if evidence_source == "LIVE_RESPONSE_DERIVED" else FIXTURE_OUTPUT_NAME)
    target = output / name
    report = build_schema_report(body, evidence_source=evidence_source, http_status=http_status,
                                 api_rcode=api_rcode, request_started_utc=started,
                                 request_completed_utc=completed, error_type=transport_error)
    report["request_attempts"] = request_attempts
    report["live_request_attempted"] = live_request_attempted or evidence_source == "LIVE_RESPONSE_DERIVED"
    atomic_write_report(target, report)
    if body is None or http_status != 200 or api_rcode != 200 or report["response_parse_status"] != "VALID_JSON":
        report["conversion_result"] = "BLOCKED_PRECONDITION"
        if report["response_parse_status"] != "VALID_JSON":
            report["conversion_error_category"] = report["parser_error_category"] or "RESPONSE_NOT_PARSEABLE"
        elif http_status != 200 or api_rcode != 200:
            report["conversion_error_category"] = "HTTP_OR_API_STATUS_FAILURE"
        elif body is None:
            report["conversion_error_category"] = "NO_RESPONSE_BODY"
        atomic_write_report(target, report)
        return report
    if report["response_ticker_status"] != "MATCH_NVDA":
        report["conversion_result"] = "BLOCKED_PRECONDITION"
        report["conversion_error_category"] = "RESPONSE_TICKER_MISMATCH_OR_UNAVAILABLE"
        atomic_write_report(target, report)
        return report
    try:
        parsed = parse_payload(body, get_symbol("NVDA"))
        report["parser_result"] = "ACCEPTED" if parsed.schema_ok else "PARTIAL"
        if not parsed.schema_ok:
            report["parser_error_category"] = _safe_error(";".join(parsed.issues)) or "PARSER_SCHEMA_PARTIAL"
        report["contract_counts"]["parsed_contract_rows"] = len(parsed.rows)
        records, audit = (converter or _default_converter)(parsed)
        check = android_contract_check("NVDA", records)
        if not check["compatible"]:
            raise ValueError("ANDROID_CSV_CONTRACT_REJECTED")
        report["conversion_result"] = "CONVERTER_ACCEPTED"
        report["conversion_audit"] = audit
        report["contract_counts"]["converted_rows"] = len(records)
        csv_path = output / "NAVI_NVDA_OPTIONS_PROVISIONAL.csv"
        write_android_csv(csv_path, records)
        from .oracle import analyze_csv
        oracle = analyze_csv(csv_path)
        identifiers = [record["contract_identifier"] for record in records]
        unique_identifiers = len(set(identifiers)) == len(identifiers)
        if oracle["symbol"] != "NVDA" or oracle["contracts"] != len(records) or not unique_identifiers:
            raise ValueError("INDEPENDENT_CSV_VALIDATION_FAILED")
        report["independent_csv_validation"] = {
            "passed": True, "symbol": oracle["symbol"], "contracts": oracle["contracts"],
            "call_contracts": oracle["call_contracts"], "put_contracts": oracle["put_contracts"],
            "expirations": oracle["expirations"], "missing_counts": oracle["missing_counts"],
            "observed_totals": oracle["observed_totals"], "volume_pcr": oracle["volume_pcr"],
            "open_interest_pcr": oracle["open_interest_pcr"], "contract_identifiers_unique": unique_identifiers,
        }
        csv_bytes = csv_path.read_bytes()
        report["csv_result"] = {"file": csv_path.name, "bytes": len(csv_bytes), "sha256": hashlib.sha256(csv_bytes).hexdigest()}
    except (ValueError, KeyError, TypeError, RuntimeError) as exc:
        report["conversion_result"] = "CONVERTER_REJECTED"
        report["conversion_error_category"] = _safe_error(exc)
    finally:
        # This replaces the already durable pre-conversion report; exceptions above cannot erase it.
        atomic_write_report(target, report)
    return report


def _dryrun_body() -> bytes:
    return json.dumps({"status": {"rCode": 200}, "data": {"symbol": "NVDA", "totalRecord": 3,
        "table": {"rows": [{"expirygroup": "December 18, 2026"},
            {"strike": "180.125", "drillDownURL": "/option-chain/nvda--261218c00180125", "c_Option": "--", "p_Option": "NVDA 261218P00180125", "c_Volume": "0", "p_Volume": "--", "c_Openinterest": "7", "p_Openinterest": "3", "nested": {"field": "secret-fixture-value"}},
            {"strike": "181.00", "drillDownURL": "/option-chain/nvda--261218c00181000", "c_Option": "NVDA 261218C00181000", "p_Option": "NVDA 261218P00181000", "c_Volume": "1", "p_Volume": "2", "c_Openinterest": "3", "p_Openinterest": "4"}]}}}).encode()


def run_fixture_dry_run(output: Path) -> dict[str, Any]:
    def fail_after_durable_report(parsed):
        path = output / FIXTURE_OUTPUT_NAME
        if not path.is_file() or path.stat().st_size == 0:
            raise AssertionError("DIAGNOSTIC_NOT_DURABLE_BEFORE_CONVERSION")
        with path.open("r", encoding="utf-8") as stream:
            prior = json.load(stream)
        if prior["conversion_result"] != "NOT_RUN":
            raise AssertionError("DIAGNOSTIC_CONVERSION_ORDER_INVALID")
        raise RuntimeError("FIXTURE_CONVERTER_FAILURE")
    report = capture_then_convert(_dryrun_body(), output, evidence_source="FIXTURE_DERIVED",
        http_status=200, api_rcode=200, started="2026-12-09T00:00:00+00:00",
        completed="2026-12-09T00:00:01+00:00", converter=fail_after_durable_report)
    return report


def run_live_once(output: Path, *, client_factory=None) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    marker = output / "nvda-live-request-count.json"
    if marker.exists():
        raise RuntimeError("NVDA_LIVE_REQUEST_ALREADY_ATTEMPTED")
    started = datetime.now(timezone.utc).isoformat()
    # Persist the one-attempt marker before entering the only network call.
    marker.write_text(json.dumps({"symbol": "NVDA", "attempts": 1}) + "\n", encoding="utf-8")
    client_factory = client_factory or NasdaqClient
    try:
        result = client_factory(timeout=30).fetch_once("NVDA")
        completed = datetime.now(timezone.utc).isoformat()
        return capture_then_convert(result.body, output, evidence_source="LIVE_RESPONSE_DERIVED",
            http_status=result.http_status, api_rcode=result.api_rcode, started=started, completed=completed,
            transport_error=result.error_type, request_attempts=1, report_name=LIVE_OUTPUT_NAME, live_request_attempted=True)
    except Exception as exc:
        completed = datetime.now(timezone.utc).isoformat()
        return capture_then_convert(None, output, evidence_source="SOURCE_DERIVED",
            http_status=None, api_rcode=None, started=started, completed=completed,
            transport_error=type(exc).__name__, request_attempts=1, report_name=LIVE_OUTPUT_NAME, live_request_attempted=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fixture-dry-run", action="store_true")
    mode.add_argument("--live-nvda-once", action="store_true")
    args = parser.parse_args()
    report = run_fixture_dry_run(args.output) if args.fixture_dry_run else run_live_once(args.output)
    print(json.dumps({"symbol": "NVDA", "evidence_source": report["evidence_source"],
        "http_status": report["http_status"], "api_rcode": report["api_rcode"],
        "conversion_result": report["conversion_result"], "diagnostic": report["report_name"]}, sort_keys=True))


if __name__ == "__main__":
    main()
