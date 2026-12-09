from __future__ import annotations
import argparse, json, os, sys
from datetime import datetime, timezone
from pathlib import Path
from options_collector.client import FetchResult
from work11f.hf06_capture import atomic_json, build_diagnostic, live_once

ROOT=Path(__file__).resolve().parents[1]
FIXTURE={"status":{"rCode":200},"data":{"symbol":"NVDA","totalRecord":2,"table":{"asOf":"fixture timestamp","rows":[{"expirygroup":"January 15, 2027"},{"strike":"120.00","c_Volume":"0","p_Volume":"12","c_Openinterest":None,"p_Openinterest":"3","c_Option":None,"p_Option":None,"drillDownURL":"/nvda--270115c00120000"}]}}}

def dry_run(out:Path,commit:str):
    result=FetchResult("NVDA",200,200,json_bytes(FIXTURE))
    d=build_diagnostic(result,source_commit=commit,captured_at="FIXTURE_TIMESTAMP")
    d["response_schema_source"]="FIXTURE_DERIVED"
    d["execution_timestamp_utc"]="FIXTURE_TIMESTAMP"
    p=out/"dry-run"/"WORK11F_HF06_NVDA_SCHEMA_DRY_RUN.json"
    sha=atomic_json(p,d)
    reread=json.loads(p.read_text(encoding="utf-8"))
    assert reread["response_schema_source"]=="FIXTURE_DERIVED" and sha
    workflow=(ROOT/".github/workflows/work11f-hf06-nvda-controlled-live-capture.yml").read_text(encoding="utf-8")
    artifact_config="if: always()" in workflow and "path: hf06-output/" in workflow and "actions/upload-artifact@v4" in workflow
    scope="work11f-hf06-nvda-controlled-live-capture" in workflow and "fetch_once(\"NVDA\")" in (ROOT/"work11f/hf06_capture.py").read_text(encoding="utf-8")
    report={"source_commit":commit,"created_utc":datetime.now(timezone.utc).isoformat(),"dry_run_source":"FIXTURE_DERIVED","diagnostic_path":str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p),"diagnostic_bytes":p.stat().st_size,"diagnostic_sha256":sha,"diagnostic_reopen_pass":True,"redaction_pass":reread["redaction"]["full_response_saved"] is False and reread["redaction"]["credentials_saved"] is False,"artifact_upload_config_valid":artifact_config,"nvda_only_scope_confirmed":scope,"live_requests":0,"csv_conversion_attempted":False}
    atomic_json(out/"WORK11F_HF06_PREFLIGHT.json",report)
    if not all((report["diagnostic_reopen_pass"],report["redaction_pass"],artifact_config,scope)): raise RuntimeError("HF06_PREFLIGHT_FAILED")
    return report

def json_bytes(value):
    import json
    return json.dumps(value,separators=(",",":" )).encode("utf-8")

def live(out:Path,commit:str):
    # Write explicit not-yet-verified gates so a later error never looks like a pass.
    for name,body in (("WORK11F_HF06_NVDA_OBSERVATION_VALIDATION.json",{"source_commit":commit,"status":"PENDING_LIVE_RESPONSE","live_api_request_count":0}), ("WORK11F_HF06_IDENTITY_VALIDATION.json",{"source_commit":commit,"status":"PENDING_LIVE_RESPONSE"}), ("WORK11F_HF06_CSV_READINESS.json",{"source_commit":commit,"csv_ready":False,"status":"PENDING_LIVE_RESPONSE"})):
        atomic_json(out/name,body)
    try:
        result=live_once(out,commit)
        status="CSV_READY" if result.get("csv_ready") else "LIVE_SCHEMA_CAPTURED_CSV_BLOCKED"
        report={"source_commit":commit,"created_utc":datetime.now(timezone.utc).isoformat(),"status":status,"live_api_request_count":1,"result":result,"android_baseline":"3fcd6e89ff1f55ce276248dadd3568f88110a842","android_repository_modified":False}
        atomic_json(out/"WORK11F_HF06_FINAL_REPORT.json",report)
        (out/"WORK11F_HF06_FINAL_REPORT.md").write_text("# WORK 11-F HF06\n\n"+json.dumps(report,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf-8")
        return 0 if result.get("csv_ready") else 2
    except Exception as exc:
        report={"source_commit":commit,"created_utc":datetime.now(timezone.utc).isoformat(),"status":"LIVE_CAPTURE_OR_CONVERSION_FAILED","live_api_request_count":1,"failure_category":type(exc).__name__,"failure_code":str(exc)[:120],"diagnostic_exists":(out/"WORK11F_HF06_NVDA_LIVE_SCHEMA_DIAGNOSTIC.json").is_file(),"android_repository_modified":False}
        atomic_json(out/"WORK11F_HF06_FINAL_REPORT.json",report)
        atomic_json(out/"WORK11F_HF06_CSV_READINESS.json",{"source_commit":commit,"csv_ready":False,"status":"BLOCKED_AFTER_SINGLE_REQUEST","failure_code":report["failure_code"],"diagnostic_exists":report["diagnostic_exists"]})
        (out/"WORK11F_HF06_FINAL_REPORT.md").write_text("# WORK 11-F HF06\n\n"+json.dumps(report,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf-8")
        print(f"HF06_LIVE_FAILURE={type(exc).__name__}:{str(exc)[:120]}",file=sys.stderr)
        return 1

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("mode",choices=("dry-run","live")); ap.add_argument("--output",type=Path,default=Path("hf06-output")); ap.add_argument("--commit",default=os.getenv("GITHUB_SHA","LOCAL")); args=ap.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    if args.mode=="dry-run": dry_run(args.output,args.commit); print("HF06_DRY_RUN=PASS; LIVE_API_REQUESTS=0"); return 0
    pre=json.loads((args.output/"WORK11F_HF06_PREFLIGHT.json").read_text(encoding="utf-8"))
    if not (pre.get("diagnostic_reopen_pass") and pre.get("redaction_pass") and pre.get("artifact_upload_config_valid") and pre.get("nvda_only_scope_confirmed")): raise SystemExit("LIVE_GATE_BLOCKED")
    return live(args.output,args.commit)
if __name__=="__main__": raise SystemExit(main())
