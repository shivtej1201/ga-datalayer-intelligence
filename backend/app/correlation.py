from .normalizer import event_key,flatten_params
IGNORED_GA_KEYS={"v","tid","gtm","_p","_dbg","_eu","_s","sid","sct","seg","dl","dt","dr","sr","ul","cid","_fv","_ss","_ee","_et"}

def comparable_ga_params(params):
    return {k:v for k,v in params.items() if k not in IGNORED_GA_KEYS and not k.startswith("_") and k not in {"en","ep.event"}}

def _short(k): return k.split(".")[-1].split("[")[0]

def parameter_diff(dl,ga):
    d=flatten_params(dl.get("payload",{})); g=comparable_ga_params(ga.get("params",{}));
    ds={_short(k):v for k,v in d.items()}; gs={_short(k):v for k,v in g.items()}
    common=set(ds)&set(gs); missing_ga=sorted(set(ds)-set(gs)); missing_dl=sorted(set(gs)-set(ds)); different=[]
    for k in sorted(common):
        if str(ds[k])!=str(gs[k]): different.append({"name":k,"data_layer":ds[k],"ga":gs[k]})
    return {"common":sorted(common),"missing_in_ga":missing_ga,"missing_in_data_layer":missing_dl,"different_values":different}

def compare_events(dl,ga):
    if event_key(dl.get("event_name"))!=event_key(ga.get("event_name")) or not event_key(dl.get("event_name")): return "UNMATCHED",0,"Event names did not match.",{}
    diff=parameter_diff(dl,ga); total=len(set(diff["common"])|set(diff["missing_in_ga"])|set(diff["missing_in_data_layer"])|{x["name"] for x in diff["different_values"]})
    ratio=len(diff["common"])/max(1,total)
    if diff["different_values"] or diff["missing_in_ga"]: return "PARAMETER_MISMATCH",round(.65+.25*ratio,2),"Event name matched but parameter coverage/value differs.",diff
    return "MATCHED",round(.85+.1*ratio,2),f"Event name matched; {len(diff['common'])} comparable parameters overlap.",diff

def build_mappings(dl_events,ga_events):
    result=[]; used=set()
    for dl in dl_events:
        candidates=[]
        for i,ga in enumerate(ga_events):
            if i in used:continue
            st,conf,reason,diff=compare_events(dl,ga)
            if conf:candidates.append((conf,i,st,reason,diff,ga))
        if candidates:
            conf,i,st,reason,diff,ga=max(candidates,key=lambda x:x[0]); used.add(i)
            delta=(ga.get("timestamp_ms") or 0)-(dl.get("timestamp_ms") or 0)
            result.append({"dl_event_id":dl["id"],"ga_observation_id":ga["id"],"dl_event_name":dl["event_name"],"ga_event_name":ga.get("event_name"),"status":st,"confidence":conf,"reason":reason,"parameter_diff":diff,"time_delta_ms":delta,"trigger_type":dl.get("trigger_type") or "unknown"})
        else:
            result.append({"dl_event_id":dl["id"],"ga_observation_id":None,"dl_event_name":dl["event_name"],"ga_event_name":None,"status":"UNMATCHED","confidence":0,"reason":"No corresponding GA network observation was found.","parameter_diff":{},"time_delta_ms":None,"trigger_type":dl.get("trigger_type") or "unknown"})
    return result
