import asyncio,json,time
from urllib.parse import urlparse,parse_qs
from playwright.async_api import async_playwright,Page
from .config import settings
from .db import db
from .normalizer import *
from .correlation import build_mappings

INIT_SCRIPT=r'''(()=>{
 const s={initial:[],pushes:[],interactions:[],gtagCalls:[],gtmSignals:[]};
 const clone=v=>{try{return JSON.parse(JSON.stringify(v))}catch(_){return String(v)}};
 const dl=Array.isArray(window.dataLayer)?window.dataLayer:[]; s.initial=dl.map(clone); if(!Array.isArray(window.dataLayer)) window.dataLayer=[];
 const originalPush=window.dataLayer.push.bind(window.dataLayer); window.dataLayer.push=function(...items){items.forEach(item=>s.pushes.push({payload:clone(item),timestamp_ms:performance.now(),triggerType:'dataLayer.push'})); return originalPush(...items)};
 const mark=(type,el)=>{s.interactions.push({type,tag:el?.tagName||'',text:(el?.innerText||el?.value||el?.getAttribute?.('aria-label')||'').trim().slice(0,160),id:el?.id||'',href:el?.href||'',type_attr:el?.getAttribute?.('type')||'',timestamp_ms:performance.now()})};
 document.addEventListener('click',e=>{const el=e.target?.closest?.('a,button,[role="button"]');if(el)mark('click',el)},true);
 document.addEventListener('submit',e=>mark('submit',e.target),true);
 const wrapGtag=(fn)=>function(){try{s.gtagCalls.push({args:Array.from(arguments).map(clone),timestamp_ms:performance.now()})}catch(_){} return fn.apply(this,arguments)};
 const install=()=>{if(typeof window.gtag==='function'&&!window.gtag.__dlWrapped){const orig=window.gtag; const w=wrapGtag(orig); w.__dlWrapped=true; window.gtag=w;}}; install(); setTimeout(install,0); setTimeout(install,500); setTimeout(install,1500);
 window.__DL_CAPTURE__=s;
})();'''

DANGEROUS=re.compile(r"delete|remove|logout|sign.?out|purchase|pay|checkout|submit|cancel|confirm|book|subscribe|login|register|save|send",re.I)

def parse_ga(url,ts):
 qs=parse_qs(urlparse(url).query); p={k:v[0] for k,v in qs.items()}; return {"measurement_id":p.get("tid") or p.get("measurement_id"),"event_name":p.get("en") or p.get("event_name"),"request_url":url,"params":p,"timestamp_ms":ts}

def parse_gtag_calls(calls):
 out=[]
 for c in calls:
  args=c.get("args",[])
  if not args:continue
  if args[0] in ("config","event","js"):
   out.append({"call_type":args[0],"measurement_id":args[1] if len(args)>1 and isinstance(args[1],str) else None,"payload":args[2] if len(args)>2 and isinstance(args[2],dict) else (args[1] if len(args)>1 and isinstance(args[1],dict) else {}),"timestamp_ms":c.get("timestamp_ms")})
 return out

async def inspect_page(page:Page,url:str):
 ga_requests=[]
 async def on_response(resp):
  u=resp.url
  if "google-analytics.com/g/collect" in u or "analytics.google.com/g/collect" in u: ga_requests.append({"url":u,"timestamp_ms":time.time()*1000})
 page.on("response",on_response)
 response=await page.goto(url,wait_until="domcontentloaded",timeout=settings.crawl_timeout_ms)
 await page.wait_for_timeout(settings.crawl_settle_ms)
 try:
  loc=page.locator("button,a,[role='button']")
  n=min(await loc.count(),20)
  for i in range(n):
   el=loc.nth(i); txt=(await el.inner_text(timeout=250) if await el.is_visible(timeout=250) else "").strip()
   href=await el.get_attribute("href")
   typ=await el.get_attribute("type")
   if typ and typ.lower()=="submit" or (txt and DANGEROUS.search(txt)) or (href and urlparse(href).netloc and urlparse(href).netloc!=urlparse(url).netloc): continue
   if await el.is_enabled(timeout=250):
    await el.click(timeout=600); await page.wait_for_timeout(400); break
 except Exception: pass
 cap=await page.evaluate("window.__DL_CAPTURE__||{initial:[],pushes:[],interactions:[],gtagCalls:[]}")
 html=await page.content()
 events=[]
 for item in cap.get("initial",[])+cap.get("pushes",[]):
  payload=item.get("payload",item) if isinstance(item,dict) else item; name=likely_event_name(payload)
  if name: events.append({"event_name":name,"trigger_type":item.get("triggerType","initial"),"payload":redact(payload) if settings.redact_sensitive_values else payload,"timestamp_ms":item.get("timestamp_ms")})
 gtag=parse_gtag_calls(cap.get("gtagCalls",[]))
 return {"status_code":response.status if response else None,"final_url":page.url,"title":await page.title(),"html":html[:settings.max_html_chars],"dl_events":events,"ga_observations":[parse_ga(x["url"],x["timestamp_ms"]) for x in ga_requests],"interactions":cap.get("interactions",[]),"gtag_calls":gtag}

async def crawl_one(job_id,url_id,url):
 last=None
 for attempt in range(1,settings.crawl_retries+2):
  try:
   async with async_playwright() as pw:
    browser=await pw.chromium.launch(headless=True); context=await browser.new_context(); await context.add_init_script(INIT_SCRIPT); page=await context.new_page(); result=await inspect_page(page,url); await browser.close()
   async with db() as conn:
    cur=await conn.execute("INSERT INTO pages(job_id,url_id,url,status_code,final_url,title,attempts) VALUES(?,?,?,?,?,?,?)",(job_id,url_id,url,result["status_code"],result["final_url"],result["title"],attempt)); page_id=cur.lastrowid
    for e in result["dl_events"]:
     cur=await conn.execute("INSERT INTO dl_events(page_id,event_name,trigger_type,payload_json,timestamp_ms) VALUES(?,?,?,?,?)",(page_id,e["event_name"],e["trigger_type"],json.dumps(e["payload"],default=str),e["timestamp_ms"])); eid=cur.lastrowid
     for k,v in flatten_params(e["payload"]).items(): await conn.execute("INSERT INTO event_parameters(page_id,source,event_id,event_name,parameter_name,parameter_value_json,value_type) VALUES(?,?,?,?,?,?,?)",(page_id,"dataLayer",eid,e["event_name"],k,json.dumps(v,default=str),value_type(v)))
     await conn.execute("INSERT INTO event_timelines(page_id,event_type,event_name,source,timestamp_ms,payload_json) VALUES(?,?,?,?,?,?)",(page_id,"DATA_LAYER",e["event_name"],e["trigger_type"],e["timestamp_ms"],json.dumps(e["payload"],default=str)))
     for f in ecommerce_diagnostics(e["payload"]): await conn.execute("INSERT INTO issues(page_id,severity,issue_code,title,description,evidence_json) VALUES(?,?,?,?,?,?)",(page_id,f["severity"],f["code"],"Ecommerce validation",f["message"],json.dumps(e["payload"],default=str)))
    for g in result["ga_observations"]:
     cur=await conn.execute("INSERT INTO ga_observations(page_id,measurement_id,event_name,request_url,params_json,timestamp_ms) VALUES(?,?,?,?,?,?)",(page_id,g["measurement_id"],g["event_name"],g["request_url"],json.dumps(g["params"],default=str),g["timestamp_ms"])); gid=cur.lastrowid
     for k,v in comparable_ga_params(g["params"]).items(): await conn.execute("INSERT INTO event_parameters(page_id,source,event_id,event_name,parameter_name,parameter_value_json,value_type) VALUES(?,?,?,?,?,?,?)",(page_id,"ga",gid,g["event_name"] or "",k,json.dumps(v,default=str),value_type(v)))
     await conn.execute("INSERT INTO event_timelines(page_id,event_type,event_name,source,timestamp_ms,payload_json) VALUES(?,?,?,?,?,?)",(page_id,"GA_NETWORK",g["event_name"],"ga4_collect",g["timestamp_ms"],json.dumps(g["params"],default=str)))
    for g in result["gtag_calls"]: await conn.execute("INSERT INTO event_timelines(page_id,event_type,event_name,source,timestamp_ms,payload_json) VALUES(?,?,?,?,?,?)",(page_id,"GTAG",g.get("call_type"),"gtag",g.get("timestamp_ms"),json.dumps(g,default=str)))
    for i in result["interactions"]: await conn.execute("INSERT INTO interactions(page_id,interaction_type,selector,label,metadata_json,timestamp_ms) VALUES(?,?,?,?,?,?)",(page_id,i["type"],i.get("id") or i.get("tag"),i.get("text",""),json.dumps(i),i.get("timestamp_ms")))
    for kind,vals in {"measurement_id":extract_measurement_ids(result["html"]),"gtm_id":extract_gtm_ids(result["html"])}.items():
     for v in vals: await conn.execute("INSERT OR IGNORE INTO tech_signals(page_id,signal_type,signal_value,evidence) VALUES(?,?,?,?)",(page_id,kind,v,"HTML/runtime source"))
    for g in result["gtag_calls"]:
     if g.get("measurement_id"): await conn.execute("INSERT OR IGNORE INTO tech_signals(page_id,signal_type,signal_value,evidence) VALUES(?,?,?,?)",(page_id,"gtag_measurement_id",g["measurement_id"],"Observed gtag() call"))
    dlrows=await (await conn.execute("SELECT * FROM dl_events WHERE page_id=?",(page_id,))).fetchall(); dl=[dict(r) for r in dlrows]
    for x in dl:x["payload"]=json.loads(x["payload_json"])
    garows=await (await conn.execute("SELECT * FROM ga_observations WHERE page_id=?",(page_id,))).fetchall(); ga=[dict(r) for r in garows]
    for x in ga:x["params"]=json.loads(x["params_json"])
    mappings=build_mappings(dl,ga); matched=0
    for m in mappings:
     await conn.execute("INSERT INTO event_mappings(page_id,dl_event_id,ga_observation_id,dl_event_name,ga_event_name,status,confidence,reason,trigger_type,time_delta_ms,parameter_diff_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",(page_id,m["dl_event_id"],m["ga_observation_id"],m["dl_event_name"],m["ga_event_name"],m["status"],m["confidence"],m["reason"],m["trigger_type"],m["time_delta_ms"],json.dumps(m["parameter_diff"])))
     matched+=int(m["status"]=="MATCHED")
     if m["status"]=="UNMATCHED": await conn.execute("INSERT INTO issues(page_id,severity,issue_code,title,description,evidence_json) VALUES(?,?,?,?,?,?)",(page_id,"HIGH","DL_WITHOUT_GA","Data Layer event not observed in GA",f"{m['dl_event_name']} was captured but no matching GA collect request was observed.",json.dumps(m)))
     elif m["status"]=="PARAMETER_MISMATCH": await conn.execute("INSERT INTO issues(page_id,severity,issue_code,title,description,evidence_json) VALUES(?,?,?,?,?,?)",(page_id,"MEDIUM","GA_PARAMETER_MISMATCH","GA/Data Layer parameter mismatch",f"{m['dl_event_name']} matched by name but parameter coverage or values differ.",json.dumps(m)))
    if not dl and ga: await conn.execute("INSERT INTO issues(page_id,severity,issue_code,title,description,evidence_json) VALUES(?,?,?,?,?,?)",(page_id,"MEDIUM","GA_WITHOUT_DL","GA observed without Data Layer","A GA4 event was observed without a corresponding Data Layer event.","{}"))
    if not ga and dl: await conn.execute("INSERT INTO issues(page_id,severity,issue_code,title,description,evidence_json) VALUES(?,?,?,?,?,?)",(page_id,"HIGH","NO_GA_OBSERVATION","No GA4 network event observed","Data Layer events were captured but no GA4 collect request was observed during the audit window.","{}"))
    if not extract_measurement_ids(result["html"]) and not any(g.get("measurement_id") for g in result["ga_observations"]): await conn.execute("INSERT INTO issues(page_id,severity,issue_code,title,description,evidence_json) VALUES(?,?,?,?,?,?)",(page_id,"MEDIUM","MEASUREMENT_ID_MISSING","GA4 Measurement ID not detected","No G-* Measurement ID was detected in the inspected HTML/runtime/network evidence.","{}"))
    if not extract_gtm_ids(result["html"]): await conn.execute("INSERT INTO issues(page_id,severity,issue_code,title,description,evidence_json) VALUES(?,?,?,?,?,?)",(page_id,"LOW","GTM_ID_MISSING","GTM container not detected","No GTM-* container ID was detected in inspected page source.","{}"))
    if any(g["call_type"]=="config" for g in result["gtag_calls"]): pass
    elif result["ga_observations"]: await conn.execute("INSERT INTO issues(page_id,severity,issue_code,title,description,evidence_json) VALUES(?,?,?,?,?,?)",(page_id,"LOW","CONFIG_NOT_OBSERVED","GA4 config call not observed","GA4 network traffic exists but a gtag config call was not observable in the page runtime.","{}"))
    issue_count=(await (await conn.execute("SELECT COUNT(*) c FROM issues WHERE page_id=?",(page_id,))).fetchone())["c"]
    score=health_score(len(dl),len(ga),matched,issue_count); await conn.execute("UPDATE pages SET health_score=? WHERE id=?",(score,page_id)); await conn.execute("UPDATE urls SET status='COMPLETED',updated_at=CURRENT_TIMESTAMP WHERE id=?",(url_id,)); await conn.commit(); return
  except Exception as exc:
   last=str(exc); await asyncio.sleep(min(2**attempt,8))
 async with db() as conn:
  await conn.execute("UPDATE urls SET status='FAILED',updated_at=CURRENT_TIMESTAMP WHERE id=?",(url_id,)); await conn.execute("INSERT INTO pages(job_id,url_id,url,attempts,error) VALUES(?,?,?,?,?)",(job_id,url_id,url,settings.crawl_retries+1,last)); await conn.commit()

async def run_job(job_id,url_ids,concurrency):
 async with db() as conn:
  await conn.execute("UPDATE crawl_jobs SET status='RUNNING',started_at=CURRENT_TIMESTAMP WHERE id=?",(job_id,)); rows=await (await conn.execute(f"SELECT id,url FROM urls WHERE id IN ({','.join('?'*len(url_ids))})",url_ids)).fetchall(); await conn.commit()
 sem=asyncio.Semaphore(concurrency)
 async def worker(row):
  async with sem: await crawl_one(job_id,row["id"],row["url"])
 await asyncio.gather(*(worker(r) for r in rows))
 async with db() as conn:
  completed=(await (await conn.execute("SELECT COUNT(*) c FROM urls WHERE status='COMPLETED'")).fetchone())["c"]; failed=(await (await conn.execute("SELECT COUNT(*) c FROM urls WHERE status='FAILED'")).fetchone())["c"]
  processed=completed+failed; await conn.execute("UPDATE crawl_jobs SET processed_urls=?,completed_urls=?,failed_urls=?,status='COMPLETED',completed_at=CURRENT_TIMESTAMP WHERE id=?",(processed,completed,failed,job_id)); await conn.commit()
