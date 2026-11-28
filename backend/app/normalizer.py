import re, hashlib
from typing import Any
SENSITIVE_RE = re.compile(r"(email|e-mail|phone|mobile|token|authorization|password|secret|card|credit|ssn|pan)", re.I)

def event_key(value: str|None)->str:
    return re.sub(r"[^a-z0-9]", "", value.lower()) if value else ""

def flatten_params(value: Any, prefix: str="")->dict[str,Any]:
    out={}
    if isinstance(value,dict):
        for k,v in value.items():
            key=f"{prefix}.{k}" if prefix else str(k); out.update(flatten_params(v,key))
    elif isinstance(value,list):
        out[prefix]=value
        for i,item in enumerate(value[:50]): out.update(flatten_params(item,f"{prefix}[{i}]"))
    else: out[prefix]=value
    return out

def redact(value: Any)->Any:
    if isinstance(value,dict): return {k:("[REDACTED]" if SENSITIVE_RE.search(str(k)) else redact(v)) for k,v in value.items()}
    if isinstance(value,list): return [redact(v) for v in value[:100]]
    return value

def likely_event_name(payload:Any)->str|None:
    if not isinstance(payload,dict): return None
    for k in ("event","event_name","eventName"):
        v=payload.get(k)
        if isinstance(v,str) and v.strip(): return v.strip()
    return None

def extract_measurement_ids(text:str)->set[str]: return set(re.findall(r"\bG-[A-Z0-9]{6,}\b",text or ""))
def extract_gtm_ids(text:str)->set[str]: return set(re.findall(r"\bGTM-[A-Z0-9]{4,}\b",text or ""))
def value_type(v:Any)->str:
    if v is None:return "null"
    if isinstance(v,bool):return "boolean"
    if isinstance(v,(int,float)):return "number"
    if isinstance(v,list):return "array"
    if isinstance(v,dict):return "object"
    return "string"

def ecommerce_diagnostics(payload:Any)->list[dict]:
    e=payload.get("ecommerce") if isinstance(payload,dict) else None
    if not isinstance(e,dict): return []
    out=[]; items=e.get("items")
    if "items" in e and not isinstance(items,list): out.append({"code":"ECOMMERCE_ITEMS_NOT_ARRAY","severity":"HIGH","message":"ecommerce.items exists but is not an array."})
    if isinstance(items,list):
        for i,item in enumerate(items):
            if not isinstance(item,dict): out.append({"code":"ECOMMERCE_ITEM_INVALID","severity":"HIGH","message":f"ecommerce.items[{i}] is not an object."}); continue
            if not item.get("item_id") and not item.get("item_name"): out.append({"code":"ECOMMERCE_ITEM_IDENTITY_MISSING","severity":"MEDIUM","message":f"ecommerce.items[{i}] has neither item_id nor item_name."})
    if "value" in e and "currency" not in e: out.append({"code":"VALUE_WITHOUT_CURRENCY","severity":"MEDIUM","message":"ecommerce.value is present but currency is missing."})
    return out

def hash_value(v:Any)->str:return hashlib.sha256(repr(v).encode()).hexdigest()[:12]

def health_score(dl,ga,matched,issues)->float:
    if not dl and not ga:return 0.0
    base=30+(20 if dl else 0)+(20 if ga else 0)+30*min(1,matched/max(dl,1)); return round(max(0,min(100,base-min(40,issues*5))),1)
