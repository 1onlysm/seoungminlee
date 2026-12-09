"""Offline audit of preserved WORK 11-F evidence; never accesses the network."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

SOURCE_COMMIT = "aaf63c38f783e2a2b0a106779b56d783539532a1"
HF03_DIAGNOSTIC_SHA256 = "3db55346115dea543e9aaba4e1f79affb447daf3b4644c6e3f5b963f4eeaa40e"
FOUR_SIDE_FIELDS = ("c_Volume", "p_Volume", "c_Openinterest", "p_Openinterest")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _path_status(diag: dict[str, Any], field: str) -> str:
    """Only explicit live diagnostic paths/presence data count as captured evidence."""
    encoded = json.dumps(diag, ensure_ascii=False, sort_keys=True)
    if f"$.data.table.rows[*].{field}" in encoded:
        return "FIELD_PRESENT"  # path observed; values still need per-row presence/type counts
    return "FIELD_NOT_CAPTURED"


def build_evidence_report(root: Path) -> dict[str, Any]:
    diag_path = root / "evidence/WORK11F_HF03_NVDA_LIVE_SCHEMA_DIAGNOSTIC.json"
    fixture_path = root / "tests/fixtures/synthetic_chain.json"
    history_path = root / "options_collector/historical_evidence.json"
    diag_bytes = diag_path.read_bytes()
    diag = json.loads(diag_bytes)
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    history = json.loads(history_path.read_text(encoding="utf-8"))
    diag_sha = hashlib.sha256(diag_bytes).hexdigest()
    if diag_sha != HF03_DIAGNOSTIC_SHA256:
        raise ValueError("HF03_DIAGNOSTIC_SHA256_MISMATCH")
    statuses = {name: _path_status(diag, name) for name in FOUR_SIDE_FIELDS}
    fixture_fields = sorted({key for row in fixture.get("data", {}).get("table", {}).get("rows", []) for key in row})
    source_raw = bool(history.get("raw_responses_included"))
    if source_raw:
        raise ValueError("UNEXPECTED_HISTORICAL_RAW_PAYLOAD_PRESENT_REVIEW_REQUIRED")
    return {
        "project": "NAVI OPTIONS LAB WORK 11-F HF05",
        "source_commit": SOURCE_COMMIT,
        "market_data_api_request_count": 0,
        "historical_nvda_real_data_found": False,
        "put_live_observations_verified": False,
        "hf03_live_diagnostic": {
            "source": "LIVE_RESPONSE_DERIVED",
            "actions_run_id": 48259900726,
            "diagnostic_path": "evidence/WORK11F_HF03_NVDA_LIVE_SCHEMA_DIAGNOSTIC.json",
            "sha256": diag_sha,
            "http_status": diag.get("http_status"),
            "api_rcode": diag.get("api_rcode"),
            "requested_symbol": diag.get("symbol_requested"),
            "row_objects": diag.get("contract_counts", {}).get("source_row_objects"),
            "strike_bearing_rows": diag.get("contract_counts", {}).get("contract_like_rows"),
            "response_ticker": diag.get("response_ticker_status"),
            "pagination": diag.get("pagination_verdict"),
            "session_date": diag.get("session_date_verdict"),
            "eod": diag.get("eod_verdict"),
            "c_option": diag.get("call_put_structure", {}).get("call_option"),
            "p_option": diag.get("call_put_structure", {}).get("put_option"),
            "drilldownurl": diag.get("call_put_structure", {}).get("drilldownurl"),
            "side_metric_field_status": statuses,
            "raw_response_preserved": diag.get("redaction", {}).get("raw_response_saved") is True,
        },
        "historical_sources": [
            {
                "location": "options_collector/historical_evidence.json",
                "source_commit": SOURCE_COMMIT,
                "evidence_type": history.get("evidence_type"),
                "source_ticker_claims": history.get("api_verified_symbols", []),
                "raw_observations_preserved": history.get("raw_responses_included", False),
                "classification": "HISTORICAL_METADATA_ONLY",
            },
            {
                "location": "tests/fixtures/synthetic_chain.json",
                "source_commit": SOURCE_COMMIT,
                "source_ticker": "SPY fixture values; not NVDA live data",
                "evidence_type": "synthetic test fixture",
                "raw_observations_preserved": False,
                "contains_four_side_fields": all(x in fixture_fields for x in FOUR_SIDE_FIELDS),
                "classification": "FIXTURE_DERIVED_NOT_MARKET_EVIDENCE",
            },
            {
                "location": "Actions run 48165504093 / 48183984980 / 48199970671 / 48259900726 artifacts",
                "evidence_type": "validation logs, hashes, sanitized diagnostics, and export summaries",
                "raw_observations_preserved": False,
                "classification": "NO_RECOVERABLE_NVDA_RAW_CHAIN",
            },
            {
                "location": "Actions run 48263287286 artifact WORK11F_HF04_OFFLINE_EVIDENCE",
                "evidence_type": "failed checkout test logs and report",
                "raw_observations_preserved": False,
                "classification": "NO_MARKET_OBSERVATIONS",
            },
        ],
        "four_field_audit": {
            field: {
                "live_status": statuses[field],
                "source_contract_mapping": "CALL" if field.startswith("c_") else "PUT",
                "fixture_presence": field in fixture_fields,
                "fixture_is_live_evidence": False,
            }
            for field in FOUR_SIDE_FIELDS
        },
        "mapping_verdict": {
            "source_parser_contract": "PAIRED_STRIKE_EXPIRY_ROW_WITH_SEPARATE_C_AND_P_FIELDS",
            "live_call_volume_verified": False,
            "live_put_volume_verified": False,
            "live_call_oi_verified": False,
            "live_put_oi_verified": False,
            "expiration_source_contract": "expiry heading inherited by following strike rows in parser",
            "strike_source_contract": "row strike copied from source row",
            "root_ticker_provenance_live": False,
            "pagination_scope_verified": False,
        },
        "internal_identity": {
            "candidate_tuple": ["underlying_symbol", "expiration", "strike", "option_side"],
            "current_nvda_eligibility": "NO",
            "reason": "Live ticker provenance, all four side metrics, and pagination scope are not established from retained raw observations.",
            "identity_kind_if_future_gates_pass": "INTERNAL_ANALYTICAL_ID",
            "provider_contract_id": False,
            "occ_contract_symbol": False,
            "duplicate_policy": "Reject conflicting duplicate tuple keys; never merge distinct rows silently.",
        },
        "nvda_full_csv_ready": False,
    }


def build_next_capture_contract() -> dict[str, Any]:
    return {
        "project": "NAVI OPTIONS LAB WORK 11-F HF05",
        "execution_status": "SPECIFICATION_ONLY_NOT_EXECUTED",
        "authorized_in_hf05": False,
        "required_response_scope": "one separately authorized NVDA options-chain capture; no retries unless separately authorized",
        "allowlisted_per_row_fields": [
            "c_Volume", "p_Volume", "c_Openinterest", "p_Openinterest",
            "strike", "expiryDate", "expirygroup", "drillDownURL", "c_Option", "p_Option",
        ],
        "required_aggregates": [
            "field presence/missing/null/explicit-zero counts per side and metric",
            "row count and expiry count",
            "ticker provenance path and value",
            "expiration and strike path/type",
            "identity paths per side; at most two redacted examples per side",
            "totalRecord and page/offset metadata with completeness decision",
            "request and response timestamps; session-date availability; EOD state",
            "converter row counts by CALL/PUT and exact blocker categories",
        ],
        "durability_order": [
            "receive single response", "validate HTTP/API status", "write allowlisted schema report temp",
            "validate report/redaction/hash", "atomically finalize report", "verify nonempty file",
            "only then run converter", "upload diagnostic with always-run condition even if conversion fails",
        ],
        "must_not_capture": ["raw response body", "credentials", "headers", "cookies", "unrelated market values"],
        "readiness_gates": [
            "offline suite green and network-isolation guard active",
            "diagnostic durability dry-run green",
            "artifact upload path confirmed",
            "explicit live request authorization present",
            "all target/symbol scope restrictions checked",
        ],
    }
