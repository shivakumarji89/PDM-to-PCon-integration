"""Import OBX batches into one pCon Basket quote; no Update or Export automation.

Usage: python step24_import_batches.py SOURCE_DIR [--profile PATH]
Each OBX is one batch (maximum 5,000 articles). After all imports verify, the
headed Basket window stays open for the user's manual Update Article action.
"""
import argparse, base64, hashlib, json, logging, re, time, xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PROFILE_DEFAULT = Path(r"C:\pcon_automation\chrome_profile")
REPORT_DEFAULT = Path.home() / "pcon_import_only_runs"
MENU_ICON = 'i[data-icon-name="mdi-menu"]'
CLOSE_ICON = "\U000f0156"

DROP_JS = r"""async ({b64, name}) => {
 const bin=atob(b64), bytes=new Uint8Array(bin.length);
 for(let i=0;i<bin.length;i++) bytes[i]=bin.charCodeAt(i);
 const file=new File([bytes],name,{type:'application/octet-stream',lastModified:Date.now()});
 const dt=new DataTransfer(); dt.items.add(file);
 const zone=document.querySelector('.ms-Dialog [class*=dropzone-]');
 if(!zone) return {ok:false,why:'no dropzone'};
 for(const type of ['dragenter','dragover','drop'])
   zone.dispatchEvent(new DragEvent(type,{bubbles:true,cancelable:true,dataTransfer:dt}));
 return {ok:true,fileName:dt.files[0].name,size:dt.files[0].size};
}"""
SCROLLERS_JS = r"""() => [...document.querySelectorAll('*')].filter(e => {
 const s=getComputedStyle(e);
 return ['auto','scroll'].includes(s.overflowY) && e.scrollHeight>e.clientHeight+30 && e.clientHeight>100;
}).map((e,i)=>{e.setAttribute('data-pw-scroll',i);return {i,sh:e.scrollHeight,pipes:(e.innerText||'').split(' | ').length-1};})"""
CELLS_JS = r"""idx => {
 const root=idx===null?document:document.querySelector('[data-pw-scroll="'+idx+'"]');
 return [...root.querySelectorAll('.ms-List-cell')].map(c=>({
  text:c.innerText||'',selected:!!c.querySelector('[class*=SelectedItem]')}));
}"""

class ImportStop(RuntimeError): pass

def final_number(article):
    node=article.find("artNr[@type='final']")
    return (node.text or "").strip() if node is not None and node.text else None

def inspect_obx(path, limit):
    raw=path.read_bytes()
    try: root=ET.fromstring(raw)
    except ET.ParseError as exc: raise ImportStop(f"{path.name}: invalid OBX XML: {exc}") from exc
    items=root.find("items")
    articles=items.findall("bskArticle") if items is not None else []
    finals=[final_number(a) for a in articles]
    if not articles: raise ImportStop(f"{path.name}: no top-level bskArticle entries")
    if len(articles)>limit: raise ImportStop(f"{path.name}: {len(articles)} articles exceeds {limit}")
    if any(not n for n in finals): raise ImportStop(f"{path.name}: missing final article number")
    if len(set(finals))!=len(finals): raise ImportStop(f"{path.name}: duplicate final article numbers")
    return {"path":path,"filename":path.name,"bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest(),
            "article_count":len(articles),"finals":finals}

def inventory(source, limit):
    paths=sorted(p for p in source.rglob("*") if p.is_file() and p.suffix.lower()==".obx")
    if not paths: raise ImportStop(f"No OBX files found under {source}")
    records=[inspect_obx(p,limit) for p in paths]
    owners={}
    for rec in records:
        for number in rec["finals"]: owners.setdefault(number,[]).append(rec["filename"])
    dup={n:names for n,names in owners.items() if len(names)>1}
    if dup: raise ImportStop(f"Article numbers repeat across OBX batches: {list(dup.items())[:10]}")
    return records

def visible_dialogs(page):
    out=[]
    for selector in ("[role=dialog]","[role=alertdialog]",".ms-Dialog",".ms-MessageBar"):
        loc=page.locator(selector)
        for i in range(loc.count()):
            if loc.nth(i).is_visible(): out.append((selector,loc.nth(i).inner_text()[:1200]))
    return out

def wait_import_settled(page, timeout):
    started=time.time(); previous=None; stable=0
    while time.time()-started<timeout:
        body=page.inner_text("body")
        stable=stable+1 if body==previous and "No articles yet" not in body and not visible_dialogs(page) else 0
        if stable>=8: return round(time.time()-started,1)
        previous=body; page.wait_for_timeout(1000)
    raise ImportStop(f"Import did not settle within {timeout}s")

def parse_row(text):
    lines=[x.strip() for x in text.splitlines() if x.strip()]
    if not lines or not re.fullmatch(r"\d+",lines[0]): return None
    info=next((i for i,x in enumerate(lines) if " | " in x),None)
    return {"row":int(lines[0]),"article":lines[info].split(" | ")[0].strip() if info is not None else None}

def harvest(page, scroll_index, expected):
    rows={}
    def read():
        for cell in page.evaluate(CELLS_JS,scroll_index):
            item=parse_row(cell["text"])
            if item:
                item["selected"]=bool(cell["selected"]); rows[item["row"]]=item
    if scroll_index is None:
        for _ in range(3): read(); page.wait_for_timeout(400)
    else:
        sc=page.locator('[data-pw-scroll="'+str(scroll_index)+'"]')
        sc.evaluate("e=>e.scrollTop=0"); page.wait_for_timeout(400)
        last=-1; bottom=0; steps=0
        while steps<5000:
            read()
            top,height,total=sc.evaluate("e=>[e.scrollTop,e.clientHeight,e.scrollHeight]")
            if top+height>=total-2 or top==last:
                bottom+=1
                if bottom>=3: break
                page.wait_for_timeout(600); continue
            last=top; bottom=0
            sc.evaluate("e=>e.scrollTop+=Math.max(100,e.clientHeight*.35)")
            page.wait_for_timeout(250); steps+=1
        sc.evaluate("e=>e.scrollTop=0")
        # Revisit missing virtualized rows once with smaller, targeted scrolls.
        missing=[n for n in range(1,expected+1) if not rows.get(n,{}).get("article")]
        total=sc.evaluate("e=>e.scrollHeight")
        for n in missing:
            sc.evaluate("(e,y)=>e.scrollTop=y",max(0,int((n-2)*total/expected)))
            page.wait_for_timeout(700); read()
    return rows

def start_quote(page):
    page.goto("https://basket.pcon-solutions.com/",wait_until="domcontentloaded",timeout=60000)
    page.wait_for_load_state("networkidle",timeout=30000)
    if "login" in page.url.lower(): raise ImportStop("Profile is not authenticated; sign in and rerun")
    if "New Quote" not in page.inner_text("body") or visible_dialogs(page):
        raise ImportStop(f"Unexpected Basket start state: {visible_dialogs(page)}")
    page.get_by_text("New Quote",exact=True).click(); page.wait_for_timeout(2500)
    close=page.get_by_role("button").filter(has_text=CLOSE_ICON)
    if close.count()>1: raise ImportStop("New Quote close button is ambiguous")
    if close.count()==1: close.click()
    page.wait_for_timeout(1000)
    if "No articles yet" not in page.inner_text("body"):
        raise ImportStop("New quote does not appear empty; refusing to import")

def import_file(page,rec):
    page.locator(MENU_ICON).click(); page.wait_for_timeout(500)
    page.get_by_text("Import",exact=True).click(); page.wait_for_timeout(500)
    page.get_by_text("pCon Article list (OBX)",exact=True).click()
    page.locator(".ms-Dialog").wait_for(state="visible",timeout=15000)
    dropped=page.evaluate(DROP_JS,{"b64":base64.b64encode(rec["path"].read_bytes()).decode("ascii"),"name":rec["filename"]})
    if not dropped.get("ok"): raise ImportStop(f"{rec['filename']}: drop failed: {dropped}")
    timeout=max(900,int(180+rec["bytes"]/1_000_000*180))
    return wait_import_settled(page,timeout)

def verify_quote(page, expected):
    candidates=[x for x in page.evaluate(SCROLLERS_JS) if x["pipes"]>=3]
    if candidates: index=max(candidates,key=lambda x:x["sh"])["i"]
    elif len(expected)<=12 and page.locator(".ms-List-cell").count(): index=None
    else: raise ImportStop("Article grid scroller not found; cumulative import cannot be verified")
    rows=harvest(page,index,len(expected))
    actual=[rows.get(n,{}).get("article") for n in range(1,len(expected)+1)]
    selected=sum(bool(rows.get(n,{}).get("selected")) for n in range(1,len(expected)+1))
    if len(rows)!=len(expected): raise ImportStop(f"Grid rows {len(rows)} != expected {len(expected)}")
    if actual!=expected:
        mismatches=[(i+1,expected[i],actual[i]) for i in range(len(expected)) if expected[i]!=actual[i]]
        raise ImportStop(f"Article order/content mismatch: {mismatches[:12]}")
    if selected!=len(expected): raise ImportStop(f"Selected rows {selected} != expected {len(expected)}")
    return {"grid_rows":len(rows),"selected_rows":selected,"article_numbers_match_in_order":True}

def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source_dir",type=Path)
    ap.add_argument("--profile",type=Path,default=PROFILE_DEFAULT)
    ap.add_argument("--report-dir",type=Path,default=REPORT_DEFAULT)
    ap.add_argument("--max-per-file",type=int,default=5000)
    args=ap.parse_args(argv)
    if not 1<=args.max_per_file<=5000: ap.error("--max-per-file must be 1..5000")
    source=args.source_dir.expanduser().resolve()
    if not source.is_dir(): ap.error(f"Source directory not found: {source}")
    profile=args.profile.expanduser().resolve()
    args.report_dir=args.report_dir.expanduser().resolve()
    args.report_dir.mkdir(parents=True,exist_ok=True)
    run_dir=args.report_dir/datetime.now().strftime("import_%Y%m%d_%H%M%S")
    run_dir.mkdir()
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(run_dir/"import.log",encoding="utf-8"),logging.StreamHandler()])
    log=logging.getLogger("basket_import_only")
    records=inventory(source,args.max_per_file)
    total=sum(x["article_count"] for x in records)
    expected=[]; report={"mode":"import_only_manual_update","source_dir":str(source),"started":datetime.now().isoformat(timespec="seconds"),
        "total_expected_articles":total,"batches":[],"update_clicked_by_script":False,"exported_by_script":False,"status":"RUNNING"}
    (run_dir/"inventory.json").write_text(json.dumps([
        {"filename":x["filename"],"article_count":x["article_count"],"bytes":x["bytes"],"sha256":x["sha256"]} for x in records
    ],indent=2),encoding="utf-8")
    log.info("Preflight passed: %d files, %d articles; one quote will be used",len(records),total)
    with sync_playwright() as pw:
        context=pw.chromium.launch_persistent_context(user_data_dir=str(profile),headless=False,viewport={"width":1440,"height":900})
        page=context.pages[0] if context.pages else context.new_page()
        try:
            start_quote(page)
            for i,rec in enumerate(records,1):
                log.info("[%d/%d] Importing %s (%d)",i,len(records),rec["filename"],rec["article_count"])
                seconds=import_file(page,rec)
                expected.extend(rec["finals"])
                check=verify_quote(page,expected)
                report["batches"].append({"index":i,"filename":rec["filename"],"article_count":rec["article_count"],
                    "cumulative_count":len(expected),"import_seconds":seconds,"sha256":rec["sha256"],"verification":check,"status":"VERIFIED"})
                (run_dir/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
                log.info("Verified cumulative import: %d/%d",check["grid_rows"],len(expected))
            report["status"]="ALL_BATCHES_IMPORTED_AND_VERIFIED"
            report["finished_import"]=datetime.now().isoformat(timespec="seconds")
            report["manual_action_required"]="Perform Update Article manually. Script did not click Update or Export."
            (run_dir/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
            print(f"\nAll {total} articles imported and verified in one quote.")
            print("Update Article has NOT been clicked. Export has NOT been run.")
            print(f"Report: {run_dir/'report.json'}")
            input("Complete the manual Basket action, then press Enter here to close the browser...")
        except Exception as exc:
            report.update(status="STOPPED",error=f"{type(exc).__name__}: {exc}",stopped_at=datetime.now().isoformat(timespec="seconds"))
            (run_dir/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
            log.exception("Stopped safely; no Update or Export action was issued")
            print(f"\nSTOPPED: {exc}\nBasket left open for inspection. Report: {run_dir/'report.json'}")
            input("Press Enter when ready to close the browser...")
        finally:
            context.close()

if __name__=="__main__": main()
