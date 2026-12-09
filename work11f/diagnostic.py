"""Single-request NVDA schema forensics with allowlisted, bounded output only."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from options_collector.client import BASE, NasdaqClient
from options_collector.parser import parse_payload
from options_collector.registry import get_symbol
from .revalidate import make_android_records

SOURCE_COMMIT = "28d962dee4503ba8eb5f18f97d5d651b8d0ec67a"
OUTPUT_NAME = "WORK11F_HF02_NVDA_SCHEMA_DIAGNOSTIC.json"
IDENTITY_NAMES = {
    "contract_symbol", "contractsymbol", "option_symbol", "optionsymbol",
    "symbol", "contract_id", "contractid", "instrument_id", "instrumentid",
    "c_option", "p_option", "call_option", "put_option", "calloption", "putoption",
    "drilldownurl",
}
EXPIRATION_NAMES = {"expiration", "expiration_date", "expirationdate", "expiry", "expirydate", "expirygroup", "expiration_group"}
STRIKE_NAMES = {"strike", "strike_price", "strikeprice"}
TIMESTAMP_NAMES = {"asof", "as_of", "timestamp", "updatedat", "updated_at", "lastupdated", "last_updated", "asofdate"}
PAGINATION_NAMES = {"totalrecord", "total_records", "page", "pageindex", "offset", "limit", "nextpage", "hasmore", "has_more", "pagination"}
OSI = re.compile(r"(?:^|\s)([A-Z0-9.]{1,12})\s*-*(\d{6})([CP])(\d{8})$", re.IGNORECASE)
ROUTE = re.compile(r"([A-Z0-9.]{1,12})-*(\d{6})([CP])(\d{8})$", re.IGNORECASE)
MAX_NODES = 50_000
MAX_DEPTH = 10


def _kind(value: Any) -> str:
    if value is None: return "null"
    if isinstance(value, bool): return "boolean"
    if isinstance(value, dict): return "object"
    if isinstance(value, list): return "array"
    if isinstance(value, str): return "string"
    if isinstance(value, (int, float)): return "number"
    return "other"


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9_]", "", value.lower())


def _side_from(path: str, key: str, value: Any) -> str | None:
    normalized = _norm(key)
    lower_path = path.lower()
    if normalized.startswith(("c_", "call")) or ".call" in lower_path or "calls" in lower_path:
        return "CALL"
    if normalized.startswith(("p_", "put")) or ".put" in lower_path or "puts" in lower_path:
        return "PUT"
    if normalized == "drilldownurl" and isinstance(value, str):
        slug = value.rstrip("/").split("/")[-1]
        match = ROUTE.search(slug.upper())
        if match: return "CALL" if match.group(3).upper() == "C" else "PUT"
    return None


def _identifier_example(key: str, value: Any) -> str | None:
    if not isinstance(value, str): return None
    normalized = _norm(key)
    if normalized == "drilldownurl":
        value = value.rstrip("/").split("/")[-1]
        return value[:80] if ROUTE.search(value.upper()) else None
    if normalized not in IDENTITY_NAMES: return None
    text = value.strip()
    return text[:80] if OSI.search(text.upper()) or ROUTE.search(text.upper()) else None


def _walk(value: Any, path: str = "$", depth: int = 0):
    """Yield only key/type/value tuples; caller retains values only on strict allowlist."""
    count = 0
    stack = [(value, path, depth)]
    while stack and count < MAX_NODES:
        node, node_path, node_depth = stack.pop()
        count += 1
        if node_depth >= MAX_DEPTH: continue
        if isinstance(node, dict):
            for key, child in reversed(list(node.items())):
                safe_key = str(key)[:128]
                child_path = f"{node_path}.{safe_key}"
                yield child_path, safe_key, child
                if isinstance(child, (dict, list)):
                    stack.append((child, child_path, node_depth + 1))
        elif isinstance(node, list):
            for index, child in reversed(list(enumerate(node[:5000]))):
                child_path = f"{node_path}[{index}]"
                if isinstance(child, (dict, list)):
                    stack.append((child, child_path, node_depth + 1))
    return count


def build_schema_report(body: bytes | None, *, http_status: int | None, api_rcode: int | None,
                        request_started_utc: str, request_completed_utc: str,
                        error_type: str | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {
        "report_name": OUTPUT_NAME,
        "source_repository_commit": SOURCE_COMMIT,
        "diagnostic_timestamp_utc": request_completed_utc,
        "request_started_utc": request_started_utc,
        "request_completed_utc": request_completed_utc,
        "symbol_requested": "NVDA",
        "provider": "Nasdaq quote option-chain endpoint",
        "request_endpoint_template": BASE,
        "http_status": http_status,
        "api_rcode": api_rcode,
        "response_bytes": len(body) if body is not None else None,
        "response_sha256": hashlib.sha256(body).hexdigest() if body is not None else None,
        "error_type": error_type,
        "response_parse_status": "NOT_RUN",
        "top_level_key_paths": [],
        "direct_structure": [],
        "contract_array_location": None,
        "call_put_structure": {"field_paths": [], "counts_by_route_side": {"CALL": 0, "PUT": 0, "UNKNOWN": 0}},
        "identity_field_candidates": [],
        "verified_identity_field_paths": [],
        "identity_examples": {"CALL": [], "PUT": []},
        "expiration_field_paths": [],
        "strike_field_paths": [],
        "timestamp_field_paths": [],
        "source_timestamp_availability": "UNKNOWN_NO_RESPONSE",
        "pagination_metadata_field_paths": [],
        "pagination_completeness": "UNVERIFIED_NO_PAGINATION_METADATA",
        "market_session_date": "SESSION_DATE_UNAVAILABLE",
        "eod_status": "EOD_UNVERIFIED",
        "missing_identity_components": {"call_option_field_missing_or_empty": None, "put_option_field_missing_or_empty": None,
                                        "call_route_identity_count": 0, "put_route_identity_count": 0},
        "contract_counts": {"parsed_contract_rows": None, "source_row_objects": None},
        "conversion_result": "NOT_RUN",
        "conversion_error_category": None,
        "redaction": {"raw_response_saved": False, "headers_or_credentials_saved": False,
                      "arbitrary_field_values_saved": False, "identifier_examples_max_per_side": 2},
    }
    if body is None:
        report["response_parse_status"] = "NO_BODY"
        report["conversion_result"] = "BLOCKED_NO_RESPONSE_BODY"
        return report
    try:
        root = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        report["response_parse_status"] = "INVALID_JSON"
        report["conversion_result"] = "BLOCKED_INVALID_JSON"
        return report
    if not isinstance(root, dict):
        report["response_parse_status"] = "ROOT_NOT_OBJECT"
        report["conversion_result"] = "BLOCKED_ROOT_SHAPE"
        return report

    report["response_parse_status"] = "VALID_JSON"
    report["top_level_key_paths"] = sorted(f"$.{str(k)[:128]}" for k in root.keys())
    for parent_path, parent in (("$", root), ("$.data", root.get("data")),
                                ("$.data.table", (root.get("data") or {}).get("table") if isinstance(root.get("data"), dict) else None)):
        if isinstance(parent, dict):
            report["direct_structure"].append({"path": parent_path, "type": "object", "fields": [
                {"path": f"{parent_path}.{str(k)[:128]}", "type": _kind(v)} for k, v in sorted(parent.items(), key=lambda x: str(x[0]))]})

    data = root.get("data") if isinstance(root.get("data"), dict) else {}
    table = data.get("table") if isinstance(data.get("table"), dict) else {}
    rows = table.get("rows") if isinstance(table.get("rows"), list) else None
    if rows is not None:
        report["contract_array_location"] = "$.data.table.rows"
        objects = [r for r in rows if isinstance(r, dict)]
        report["contract_counts"]["source_row_objects"] = len(objects)
        contracts = [r for r in objects if (r.get("strike") not in (None, "", "--") or r.get("strikePrice") not in (None, "", "--"))]
        report["contract_counts"]["contract_like_rows"] = len(contracts)
        sample_rows = contracts[:3]
        report["call_put_structure"]["field_paths"] = sorted({
            f"$.data.table.rows[*].{str(k)[:128]}" for row in sample_rows for k in row
            if _norm(str(k)).startswith(("c_", "p_", "call", "put"))
        })
        call_missing = sum(not isinstance(r.get("c_Option"), str) or not r.get("c_Option", "").strip() or r.get("c_Option") == "--" for r in contracts)
        put_missing = sum(not isinstance(r.get("p_Option"), str) or not r.get("p_Option", "").strip() or r.get("p_Option") == "--" for r in contracts)
        report["missing_identity_components"]["call_option_field_missing_or_empty"] = call_missing
        report["missing_identity_components"]["put_option_field_missing_or_empty"] = put_missing

    report["source_timestamp_availability"] = "SOURCE_TIMESTAMP_FIELD_PRESENT_UNVERIFIED" if (
        any(isinstance(data.get(k), str) and data.get(k) for k in ("lastTrade", "timestamp", "asOf")) or
        any(isinstance(table.get(k), str) and table.get(k) for k in ("asOf", "timestamp", "updatedAt"))
    ) else "SOURCE_TIMESTAMP_UNAVAILABLE"

    candidate_presence: dict[str, dict[str, Any]] = {}
    examples = {"CALL": [], "PUT": []}
    route_counts = {"CALL": 0, "PUT": 0, "UNKNOWN": 0}
    for path, key, value in _walk(root):
        norm = _norm(key)
        kind = _kind(value)
        if norm in IDENTITY_NAMES:
            template_path = re.sub(r"\[\d+\]", "[*]", path)
            item = candidate_presence.setdefault(template_path, {"path": template_path, "observed_types": {}, "present_count": 0,
                "validated_identity_value_count": 0, "side": _side_from(path, key, value) or "UNCLASSIFIED"})
            item["observed_types"][kind] = item["observed_types"].get(kind, 0) + 1
            item["present_count"] += 1
            side = _side_from(path, key, value)
            example = _identifier_example(key, value)
            if example:
                item["validated_identity_value_count"] += 1
            if norm == "drilldownurl" and example and side in ("CALL", "PUT"):
                route_counts[side] += 1
            if example and side in ("CALL", "PUT") and len(examples[side]) < 2:
                examples[side].append({"path": path, "value": example, "type": kind})
        template_path = re.sub(r"\[\d+\]", "[*]", path)
        if norm in EXPIRATION_NAMES: report["expiration_field_paths"].append({"path": template_path, "type": kind})
        if norm in STRIKE_NAMES: report["strike_field_paths"].append({"path": template_path, "type": kind})
        if norm in TIMESTAMP_NAMES: report["timestamp_field_paths"].append({"path": template_path, "type": kind})
        if norm in PAGINATION_NAMES: report["pagination_metadata_field_paths"].append({"path": template_path, "type": kind})

    report["identity_field_candidates"] = sorted(candidate_presence.values(), key=lambda x: x["path"])
    verified = []
    for item in report["identity_field_candidates"]:
        path = item["path"]
        if item["validated_identity_value_count"]:
            meaning = "provider route slug with root/date/side/strike pattern" if path.endswith(".drillDownURL") else "source value matches OCC-like root/date/side/strike pattern"
            verified.append({"path": path, "observed_types": item["observed_types"], "meaning": meaning,
                             "validated_identity_value_count": item["validated_identity_value_count"]})
    report["verified_identity_field_paths"] = verified
    report["identity_examples"] = examples
    report["missing_identity_components"]["call_route_identity_count"] = route_counts["CALL"]
    report["missing_identity_components"]["put_route_identity_count"] = route_counts["PUT"]
    report["call_put_structure"]["counts_by_route_side"] = route_counts
    for key in ("expiration_field_paths", "strike_field_paths", "timestamp_field_paths", "pagination_metadata_field_paths"):
        report[key] = sorted({(x["path"], x["type"]): x for x in report[key]}.values(), key=lambda x: x["path"])

    try:
        parsed = parse_payload(body, get_symbol("NVDA"))
        report["contract_counts"]["parsed_contract_rows"] = len(parsed.rows)
        records, audit = make_android_records("NVDA", parsed)
        report["conversion_result"] = "CONVERTER_ACCEPTED"
        report["conversion_audit"] = audit
        report["android_contract_rows_produced"] = len(records)
    except (ValueError, KeyError, TypeError) as exc:
        reason = str(exc)
        report["conversion_result"] = "CONVERTER_REJECTED"
        report["conversion_error_category"] = reason if re.fullmatch(r"[A-Z0-9_:.-]{1,120}", reason) else type(exc).__name__
    return report


def build_source_derived_report() -> dict[str, Any]:
    """Create a report from committed source and prior sanitized failure evidence only."""
    return {
        "report_name": OUTPUT_NAME,
        "evidence_origin": "SOURCE_DERIVED_PLUS_PRIOR_HF01_SANITIZED_FAILURE; NO_HF02_LIVE_RESPONSE_PRESERVED",
        "source_repository_commit": SOURCE_COMMIT,
        "diagnostic_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "symbol_scope": "NVDA_ONLY",
        "live_api_attempt_count": 1,
        "live_api_http_status": "UNAVAILABLE_RESPONSE_NOT_PRESERVED",
        "live_api_rcode": "UNAVAILABLE_RESPONSE_NOT_PRESERVED",
        "prior_hf01_error": "CONTRACT_IDENTITY_UNAVAILABLE:CALL",
        "prior_hf01_raw_response_retained": False,
        "request_endpoint": "NasdaqClient.BASE: /api/quote/{symbol}/option-chain?assetclass={assetclass}&limit=20000&fromdate=all",
        "contract_array_location": {"path": "$.data.table.rows", "evidence": "options_collector/parser.py:34-37"},
        "row_structure": [
            {"path": "$.data.table.rows[*]", "description": "expiry heading rows use expirygroup; contract-like rows use strike", "evidence": "options_collector/parser.py:43-76"},
            {"path": "$.data.table.rows[*].drillDownURL", "type": "string when present", "description": "source comment documents a Nasdaq call-route slug containing root, YYMMDD, C/P, and 8-digit strike; parser extracts root and route side", "evidence": "options_collector/parser.py:106-129"},
            {"path": "$.data.table.rows[*].c_Option", "description": "snapshot stores the provider call_option value", "evidence": "options_collector/snapshot.py:41-45"},
            {"path": "$.data.table.rows[*].p_Option", "description": "snapshot stores the provider put_option value", "evidence": "options_collector/snapshot.py:41-45"},
        ],
        "identity_findings": {
            "call_route_slug": "SOURCE_DOCUMENTED_PROVIDER_ROUTE_ID; not labeled as an OCC symbol",
            "call_option_field": "HF01 converter checked c_Option only before failing; actual alternate field path not preserved",
            "put_option_field": "p_Option is the collector's stored provider field; actual response representation unresolved",
            "nested_identity_fields": "No source parser normalization for nested CALL/PUT identity maps found in inspected modules",
            "composite_identifier": "Not constructed; would require live evidence and component validation",
        },
        "expiration_paths": ["$.data.table.rows[*].expirygroup", "$.data.table.rows[*].expiryDate", "$.data.table.rows[*].expirationDate"],
        "strike_paths": ["$.data.table.rows[*].strike", "$.data.table.rows[*].strikePrice (legacy fixture fallback)"],
        "call_put_paths": ["$.data.table.rows[*].c_Option", "$.data.table.rows[*].p_Option", "$.data.table.rows[*].c_Volume", "$.data.table.rows[*].p_Volume", "$.data.table.rows[*].c_Openinterest", "$.data.table.rows[*].p_Openinterest"],
        "timestamp_status": "CHAIN_ASOF_FIELD_OPTIONAL; source timestamps remain unverified",
        "pagination_status": "NO_PAGINATION_METADATA_PATH_CONFIRMED; response-scope count is not proof of full pagination",
        "conversion_status": "ROUTE_ID_FALLBACK_IMPLEMENTED_FOR_EXACT_MATCHING_SIDE_ONLY; PUT_REPRESENTATION_REMAINS_UNRESOLVED",
        "redaction": {"raw_response_saved": False, "credentials_saved": False, "arbitrary_market_values_saved": False,
                      "live_identifier_examples": 0},
    }


def run_once(output: Path, *, client_factory=None) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    if client_factory is None:
        client_factory = NasdaqClient
    client = client_factory(timeout=30)
    started = datetime.now(timezone.utc).isoformat()
    try:
        result = client.fetch_once("NVDA")
        completed = datetime.now(timezone.utc).isoformat()
        report = build_schema_report(result.body, http_status=result.http_status, api_rcode=result.api_rcode,
                                     request_started_utc=started, request_completed_utc=completed,
                                     error_type=result.error_type)
    except Exception as exc:
        completed = datetime.now(timezone.utc).isoformat()
        report = build_schema_report(None, http_status=None, api_rcode=None,
                                     request_started_utc=started, request_completed_utc=completed,
                                     error_type=type(exc).__name__)
    report["request_attempts"] = 1
    target = output / OUTPUT_NAME
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("work11f-hf02-output"))
    parser.add_argument("--source-only", action="store_true", help="Write a source-derived report; does not make a network request")
    parser.add_argument("--live-nvda-probe", action="store_true", help="Makes the single permitted NVDA request; only use after explicit authorization")
    args = parser.parse_args()
    if args.source_only:
        args.output.mkdir(parents=True, exist_ok=True)
        result = build_source_derived_report()
        (args.output / OUTPUT_NAME).write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    elif args.live_nvda_probe:
        result = run_once(args.output)
    else:
        parser.error("select --source-only; live probe requires explicit --live-nvda-probe")
    print(json.dumps({"symbol": "NVDA", "http_status": result.get("http_status", "UNAVAILABLE"), "api_rcode": result.get("api_rcode", "UNAVAILABLE"),
                      "evidence_origin": result.get("evidence_origin", "LIVE_RESPONSE"),
                      "response_parse_status": result.get("response_parse_status", "NOT_AVAILABLE"), "conversion_result": result.get("conversion_result", result.get("conversion_status")),
                      "report": OUTPUT_NAME}, sort_keys=True))


if __name__ == "__main__":
    main()
