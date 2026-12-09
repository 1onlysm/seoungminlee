"""One-shot NVDA capture with sanitized, durable schema evidence before conversion."""
from __future__ import annotations
import csv, hashlib, json, os, re, tempfile
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from options_collector.client import BASE, NasdaqClient
from options_collector.parser import parse_payload
from options_collector.quality import FIELDS, classify_value
from options_collector.registry import get_symbol
from work11f.revalidate import ANDROID_FIELDS, SCHEMA, android_contract_check, _verify_osi_identity


def _type(value):
    if value is None: return "null"
    if isinstance(value, bool): return "boolean"
    if isinstance(value, dict): return "object"
    if isinstance(value, list): return "array"
    if isinstance(value, (int, float)): return "number"
    return "string"


def _root_keys(root):
    return sorted(str(k) for k in root) if isinstance(root, dict) else []


def _status_counts(rows):
    out={}
    for field in FIELDS:
        counts=Counter(); types=Counter()
        for row in rows:
            category,_=classify_value(row,field)
            counts[category]+=1
            if field in row: types[_type(row[field])]+=1
        out[field]={
            "json_path":f"$.data.table.rows[*].{field}",
            "parser_mapping":{"c_Volume":"CALL.volume","p_Volume":"PUT.volume","c_Openinterest":"CALL.open_interest","p_Openinterest":"PUT.open_interest"}[field],
            "field_state_counts":{key:counts.get(key,0) for key in ("FIELD_ABSENT","JSON_NULL","EMPTY_STRING","DASH_PLACEHOLDER","EXPLICIT_ZERO","OBSERVED_POSITIVE","NON_NUMERIC_INVALID")},
            "present_count":len(rows)-counts.get("FIELD_ABSENT",0),
            "missing_count":sum(counts.get(k,0) for k in ("FIELD_ABSENT","JSON_NULL","EMPTY_STRING","DASH_PLACEHOLDER")),
            "null_count":counts.get("JSON_NULL",0),
            "observed_zero_count":counts.get("EXPLICIT_ZERO",0),
            "positive_numeric_count":counts.get("OBSERVED_POSITIVE",0),
            "invalid_value_count":counts.get("NON_NUMERIC_INVALID",0),
            "sample_value_types":dict(sorted(types.items())),
        }
    return out


def build_diagnostic(result, *, source_commit:str, captured_at:str|None=None):
    stamp=captured_at or datetime.now(timezone.utc).isoformat()
    root={}
    status="FETCH_FAILED"
    if result.body is not None:
        try:
            root=json.loads(result.body.decode("utf-8"))
            status="RESPONSE_RECEIVED"
        except (UnicodeDecodeError,json.JSONDecodeError):
            status="RESPONSE_INVALID_JSON"
    parsed=None
    if status=="RESPONSE_RECEIVED":
        try:
            parsed=parse_payload(root,get_symbol("NVDA"))
        except Exception as exc:
            status="RESPONSE_PARSE_FAILURE:"+type(exc).__name__
            from options_collector.parser import ParsedChain
            parsed=ParsedChain("NVDA",[],None,"unknown",0,0,False,["PARSE_FAILURE"])
    else:
        from options_collector.parser import ParsedChain
        parsed=ParsedChain("NVDA",[],None,"unknown",0,0,False,[status])
    rows=parsed.rows
    roots=Counter(str(r.get("_root") or "UNAVAILABLE") for r in rows)
    exp=Counter(str(r.get("_expiration") or "UNAVAILABLE") for r in rows)
    strikes=[]
    for r in rows:
        v=r.get("_strike_value")
        if v is not None: strikes.append(str(v))
    side_presence={"CALL":sum(bool(r.get("c_Option")) or "c_Volume" in r or "c_Openinterest" in r for r in rows),
                   "PUT":sum(bool(r.get("p_Option")) or "p_Volume" in r or "p_Openinterest" in r for r in rows)}
    url_sides=Counter(str(r.get("_route_side") or "UNRECOGNIZED") for r in rows)
    ids={}
    for key in ("c_Option","p_Option","drillDownURL"):
        vals=[r.get(key) for r in rows if key in r]
        ids[key]={"present_count":len(vals),"null_count":sum(v is None for v in vals),"sample_types":dict(Counter(_type(v) for v in vals))}
    data=root.get("data") if isinstance(root,dict) else None
    table=data.get("table") if isinstance(data,dict) else None
    route_roots=set(k for k in roots if k!="UNAVAILABLE")
    strike_distribution={}
    for exp_key in sorted(exp):
        group=[r for r in rows if str(r.get("_expiration") or "UNAVAILABLE")==exp_key]
        vals=[str(r.get("_strike_value")) for r in group if r.get("_strike_value") is not None]
        strike_distribution[exp_key]={"row_count":len(group),"valid_strike_count":len(vals),"distinct_strike_count":len(set(vals))}
    ticker_source="response.data.symbol" if isinstance(data,dict) and isinstance(data.get("symbol"),str) else ("row.drillDownURL_root" if route_roots else "UNAVAILABLE")
    ticker_values=[data.get("symbol")] if ticker_source=="response.data.symbol" else sorted(route_roots)
    ticker_verified=bool(ticker_values) and all(str(x).upper()=="NVDA" for x in ticker_values)
    return {
      "schema":"work11f-hf06-live-schema-diagnostic/1.0",
      "source_commit":source_commit,"execution_timestamp_utc":stamp,"response_schema_source":"LIVE_RESPONSE_DERIVED" if result.body is not None else "LIVE_REQUEST_FAILED_NO_RESPONSE",
      "provider":"Nasdaq quote option-chain endpoint","request_symbol":"NVDA","request_count":1,"request_attempts":1,"automatic_retries":False,
      "request_scope":{"url_template":BASE.format(symbol="NVDA",assetclass=get_symbol("NVDA").assetclass),"limit":20000,"followup_pagination_requests":0},
      "http_status":result.http_status,"api_rcode":result.api_rcode,"fetch_error_category":result.error_type,"response_body_sha256":hashlib.sha256(result.body).hexdigest() if result.body is not None else None,"response_body_bytes":len(result.body) if result.body is not None else 0,
      "top_level_response_keys":_root_keys(root),"response_row_count":parsed.raw_row_count,"strike_bearing_rows":len(rows),"expiration_group_count":parsed.expiry_groups,
      "distinct_expirations":len([k for k in exp if k!="UNAVAILABLE"]),"expiration_counts":dict(sorted(exp.items())),"root_counts":dict(sorted(roots.items())),
      "strike_values":{"valid_count":len(strikes),"distinct_count":len(set(strikes)),"minimum":min(strikes,key=Decimal) if strikes else None,"maximum":max(strikes,key=Decimal) if strikes else None},"strike_distribution_by_expiration":strike_distribution,
      "side_metric_fields":_status_counts(rows),"side_rows_with_fields":side_presence,"drillDownURL_recognized_side_counts":dict(url_sides),"identity_field_presence":ids,
      "ticker_provenance":{"source_path":ticker_source,"values":ticker_values,"verified_as_NVDA":ticker_verified},
      "metadata_presence":{"data.totalRecord": isinstance(data,dict) and "totalRecord" in data,"table.totalRecord":isinstance(table,dict) and "totalRecord" in table,"table.asOf":isinstance(table,dict) and "asOf" in table,"data.lastTrade":isinstance(data,dict) and "lastTrade" in data,"session_date":"not_verified"},
      "pagination":{"reported_total":parsed.total_record,"reported_total_scope":parsed.total_record_scope,"matches_parser_scope":parsed.total_record==parsed.raw_row_count if parsed.total_record_scope=="raw_table_rows" else (parsed.total_record==len(rows) if parsed.total_record_scope=="contracts" else None),"complete":parsed.total_record==parsed.raw_row_count if parsed.total_record_scope=="raw_table_rows" else (parsed.total_record==len(rows) if parsed.total_record_scope=="contracts" else False),"note":"single response only; no pagination follow-up permitted"},
      "source_timestamps":{"table_asOf":table.get("asOf") if isinstance(table,dict) and isinstance(table.get("asOf"),(str,int,float)) else None,"option_chain_timestamp":parsed.option_chain_timestamp,"session_date":"SESSION_DATE_UNAVAILABLE","eod":"EOD_UNVERIFIED"},
      "parser":{"schema_ok":parsed.schema_ok,"issues":parsed.issues,"mapped_paths":{"rows":"$.data.table.rows[*]","expiration":"expirygroup header -> _expiration","strike":"$.data.table.rows[*].strike","call_fields":"c_*","put_fields":"p_*"}},
      "redaction":{"full_response_saved":False,"credentials_saved":False,"raw_observations_saved":False,"allowlisted_metadata_only":True}
    }


def atomic_json(path:Path, payload:dict)->str:
    path.parent.mkdir(parents=True,exist_ok=True)
    encoded=(json.dumps(payload,ensure_ascii=False,indent=2,sort_keys=True)+"\n").encode("utf-8")
    fd,tmp=tempfile.mkstemp(prefix=path.name+".",suffix=".tmp",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(encoded); f.flush(); os.fsync(f.fileno())
        check=json.loads(Path(tmp).read_text(encoding="utf-8"))
        if "redaction" in check and (check.get("redaction",{}).get("full_response_saved") is not False or check.get("redaction",{}).get("credentials_saved") is not False): raise ValueError("DIAGNOSTIC_REDACTION_INVALID")
        os.replace(tmp,path)
        dirfd=os.open(path.parent,os.O_RDONLY)
        try: os.fsync(dirfd)
        finally: os.close(dirfd)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    reopened=json.loads(path.read_text(encoding="utf-8"))
    if reopened!=payload or not path.stat().st_size: raise ValueError("DIAGNOSTIC_READBACK_INVALID")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _num(value):
    if value is None or str(value).strip() in ("","--","N/A","NA","NULL","null"): return ""
    d=Decimal(str(value).replace(",","").replace("$","").strip())
    if not d.is_finite() or d<0: raise ValueError("INVALID_OBSERVATION_NUMERIC")
    return format(d,"f")


def build_records(parsed, symbol="NVDA"):
    records=[]; seen=set(); duplicate=0
    if not parsed.rows: raise ValueError("NO_ANALYTICAL_ROWS")
    for row in parsed.rows:
        expiration=row.get("_expiration")
        strike=row.get("_strike_value")
        root=row.get("_root")
        if not expiration or strike is None or root!=symbol: raise ValueError("IDENTITY_COMPONENT_UNVERIFIED")
        if row.get("_root_class")!="STANDARD": raise ValueError("NONSTANDARD_ROOT_AMBIGUOUS")
        source_row_emitted=0
        for side,prefix,vol,oi in (("CALL","c","c_Volume","c_Openinterest"),("PUT","p","p_Volume","p_Openinterest")):
            raw_side_id=row.get(f"{prefix}_Option")
            side_has_schema=(vol in row or oi in row or (isinstance(raw_side_id,str) and bool(raw_side_id.strip())))
            if not side_has_schema: continue
            key=(symbol,expiration,format(strike,"f"),side)
            if key in seen: duplicate+=1; raise ValueError("DUPLICATE_INTERNAL_ANALYTICAL_ID")
            seen.add(key)
            opt=row.get(f"{prefix}_Option")
            if isinstance(opt,str) and opt.strip(): _verify_osi_identity(opt.strip(),side=side,expiration=expiration,strike=format(strike,"f"),root=root)
            records.append({"schema_version":SCHEMA,"underlying_symbol":symbol,"expiration":expiration,"strike":format(strike,"f"),"side":side,
                "option_symbol":str(opt).strip() if opt not in (None,"") else "","contract_identifier":("INTERNAL_ANALYTICAL_ID:"+"|".join(key)) if not opt else str(opt).strip(),
                "root":root,"volume":_num(row.get(vol)),"open_interest":_num(row.get(oi)),"quote_timestamp":"","source_asof_timestamp":""})
            source_row_emitted += 1
        if source_row_emitted == 0:
            raise ValueError("SOURCE_ROW_HAS_NO_SIDE_SCHEMA")
    if duplicate: raise ValueError("DUPLICATE_INTERNAL_ANALYTICAL_ID")
    return records


def independent_oracle(path:Path, source_pair_rows:int, parsed_rows=None):
    with path.open(newline="",encoding="utf-8") as f:
        reader=csv.DictReader(f)
        if tuple(reader.fieldnames or ())!=ANDROID_FIELDS: raise ValueError("CSV_HEADER_MISMATCH")
        rows=list(reader)
    def agg(side,field):
        vals=[]
        for r in rows:
            if r["side"]!=side or r[field]=="": continue
            vals.append(Decimal(r[field]))
        return {"observed_count":len(vals),"missing_count":sum(r["side"]==side and r[field]=="" for r in rows),"zero_count":sum(v==0 for v in vals),"observed_total":str(sum(vals,Decimal(0)))}
    cv,pv=agg("CALL","volume"),agg("PUT","volume")
    co,po=agg("CALL","open_interest"),agg("PUT","open_interest")
    def ratio(a,b): return str(Decimal(a["observed_total"])/Decimal(b["observed_total"])) if Decimal(b["observed_total"])!=0 else None
    source_checks={}
    if parsed_rows is not None:
        for source_field, side, target in (("c_Volume","CALL",cv),("p_Volume","PUT",pv),("c_Openinterest","CALL",co),("p_Openinterest","PUT",po)):
            values=[]
            for src in parsed_rows:
                value=src.get(source_field)
                if value is None or str(value).strip() in ("","--","N/A","NA","NULL","null"): continue
                try:
                    dec=Decimal(str(value).replace(",","").replace("$","").strip())
                    if dec.is_finite() and dec>=0: values.append(dec)
                except InvalidOperation: pass
            source_checks[source_field]={"source_observed_count":len(values),"csv_observed_count":target["observed_count"],"source_observed_total":str(sum(values,Decimal(0))),"csv_observed_total":target["observed_total"],"matches":len(values)==target["observed_count"] and sum(values,Decimal(0))==Decimal(target["observed_total"])}
    return {"schema_version":SCHEMA,"row_count":len(rows),"source_strike_row_count":source_pair_rows,"call_rows":sum(r["side"]=="CALL" for r in rows),"put_rows":sum(r["side"]=="PUT" for r in rows),"expiration_count":len({r["expiration"] for r in rows}),"identity_count":len({r["contract_identifier"] for r in rows}),"identity_unique":len({r["contract_identifier"] for r in rows})==len(rows),"call_volume":cv,"put_volume":pv,"call_open_interest":co,"put_open_interest":po,"volume_pcr":ratio(cv,pv),"oi_pcr":ratio(co,po),"sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"bytes":path.stat().st_size,"source_to_csv_row_reconciliation":len(rows)==2*source_pair_rows,"source_metric_reconciliation":source_checks,"all_source_metrics_match":all(x["matches"] for x in source_checks.values()) if source_checks else None}


def live_once(output:Path, source_commit:str):
    output.mkdir(parents=True,exist_ok=True)
    budget=1; calls=0
    try:
        result=NasdaqClient(timeout=30).fetch_once("NVDA")
    except Exception as exc:
        result=FetchResult("NVDA",None,None,None,type(exc).__name__,None)
    calls+=1
    if calls!=budget: raise RuntimeError("LIVE_REQUEST_BUDGET_BREACH")
    diagnostic=build_diagnostic(result,source_commit=source_commit)
    diag_path=output/"WORK11F_HF06_NVDA_LIVE_SCHEMA_DIAGNOSTIC.json"
    diag_sha=atomic_json(diag_path,diagnostic)
    if not diag_path.is_file() or hashlib.sha256(diag_path.read_bytes()).hexdigest()!=diag_sha: raise RuntimeError("DIAGNOSTIC_DURABILITY_FAILED")
    # No conversion is attempted until the live schema diagnostic has been reopened and hashed.
    if result.body is None or result.http_status!=200 or result.api_rcode!=200:
        raise RuntimeError("LIVE_HTTP_OR_API_FAILURE")
    parsed=parse_payload(result.body,get_symbol("NVDA"))
    field_metrics=diagnostic["side_metric_fields"]
    metric_gates={
      "call_volume":field_metrics["c_Volume"]["present_count"]>0 and field_metrics["c_Volume"]["positive_numeric_count"]+field_metrics["c_Volume"]["observed_zero_count"]>0,
      "put_volume":field_metrics["p_Volume"]["present_count"]>0 and field_metrics["p_Volume"]["positive_numeric_count"]+field_metrics["p_Volume"]["observed_zero_count"]>0,
      "call_oi":field_metrics["c_Openinterest"]["present_count"]>0 and field_metrics["c_Openinterest"]["positive_numeric_count"]+field_metrics["c_Openinterest"]["observed_zero_count"]>0,
      "put_oi":field_metrics["p_Openinterest"]["present_count"]>0 and field_metrics["p_Openinterest"]["positive_numeric_count"]+field_metrics["p_Openinterest"]["observed_zero_count"]>0,
    }
    gates={"ticker":diagnostic["ticker_provenance"]["verified_as_NVDA"],"pagination":diagnostic["pagination"]["complete"],
      "expiration":bool(parsed.rows) and all(r.get("_expiration") for r in parsed.rows),"strike":bool(parsed.rows) and all(r.get("_strike_value") is not None for r in parsed.rows),
      "roots":bool(parsed.rows) and all(r.get("_root_class")=="STANDARD" for r in parsed.rows),"parser":parsed.schema_ok,
      "paired_side_coverage":bool(parsed.rows) and all(all((any(k in row for k in metric_keys) or (isinstance(row.get(option_key),str) and bool(row[option_key].strip()))) for option_key,metric_keys in (("c_Option",("c_Volume","c_Openinterest")),("p_Option",("p_Volume","p_Openinterest")))) for row in parsed.rows),
      **{f"{k}_live_observed":v for k,v in metric_gates.items()}}
    blockers=[]
    try:
        records=build_records(parsed)
    except Exception as exc:
        records=[]; blockers.append(str(exc)[:100])
    identity_unique=len({r["contract_identifier"] for r in records})==len(records) and bool(records)
    gate=all(gates.values()) and identity_unique and bool(records) and not blockers
    obs={"source_commit":source_commit,"diagnostic_sha256":diag_sha,"live_api_request_count":calls,"gates":gates,"record_count":len(records),"source_strike_rows":len(parsed.rows),"internal_identity_unique":identity_unique,"csv_ready":gate,"conversion_blockers":blockers}
    atomic_json(output/"WORK11F_HF06_NVDA_OBSERVATION_VALIDATION.json",obs)
    identity={"identity_type":"INTERNAL_ANALYTICAL_ID","tuple":["underlying_symbol","expiration","strike_exact","side"],"unique":identity_unique,"component_gates":gates,"records":len(records),"native_contract_symbols_present":sum(bool(x["option_symbol"]) for x in records),"provider_or_occ_identity_claimed":False,"conversion_blockers":blockers}
    atomic_json(output/"WORK11F_HF06_IDENTITY_VALIDATION.json",identity)
    readiness={"csv_ready":gate,"blockers":[k for k,v in gates.items() if not v]+([] if identity_unique else ["IDENTITY_COLLISION_OR_NO_RECORDS"])+blockers,"eod":"EOD_UNVERIFIED","session_date":"SESSION_DATE_UNAVAILABLE","source_commit":source_commit,"diagnostic_sha256":diag_sha}
    atomic_json(output/"WORK11F_HF06_CSV_READINESS.json",readiness)
    if not gate: return {"csv_ready":False,"diagnostic_sha256":diag_sha,"gates":gates,"blockers":blockers,"record_count":len(records)}
    csv_path=output/"NAVI_NVDA_WORK11F_HF06_LIVE_PROVISIONAL.csv"
    with csv_path.open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=ANDROID_FIELDS,lineterminator="\n");writer.writeheader();writer.writerows(records)
    check=android_contract_check("NVDA",records)
    if not check["compatible"]:
        atomic_json(output/"WORK11F_HF06_CSV_READINESS.json",{**readiness,"csv_ready":False,"blockers":check["issues"]})
        raise ValueError("ANDROID_SCHEMA_INCOMPATIBLE")
    oracle=independent_oracle(csv_path,len(parsed.rows),parsed.rows)
    if not oracle["identity_unique"] or not oracle["source_to_csv_row_reconciliation"] or not oracle["all_source_metrics_match"]:
        atomic_json(output/"WORK11F_HF06_CSV_READINESS.json",{**readiness,"csv_ready":False,"blockers":["INDEPENDENT_ORACLE_FAILED"]})
        raise ValueError("INDEPENDENT_ORACLE_FAILED")
    atomic_json(output/"WORK11F_HF06_INDEPENDENT_ORACLE.json",oracle)
    return {"csv_ready":True,"diagnostic_sha256":diag_sha,"csv_sha256":oracle["sha256"],"oracle":oracle}
