from __future__ import annotations

import csv, hashlib, io, json, os, re, shutil, subprocess, threading, time, unicodedata, uuid, webbrowser
from copy import copy
from datetime import date, datetime, timezone
from difflib import SequenceMatcher
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse, unquote

import openpyxl
from .db import init_db, load_setting, save_report, save_setting
from .storage import get_storage
from .workbook_preview import inspect_xlsx
from . import estate_candidate_names, unit_rules

# core.py 位于 backend/ 包内，项目根目录是其父目录。
ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("WORK_DIR", str(ROOT / "data"))).resolve()
UPLOADS = DATA / "uploads"
OUTPUTS = DATA / "outputs"
RESOURCES = ROOT / "resources"
RULES_FILE = ROOT / "data" / "rules.json"
DOWNLOADS_FILE = DATA / "downloads.json"
STATIC = ROOT / "frontend" / "dist"
for p in (DATA, UPLOADS, OUTPUTS, RESOURCES): p.mkdir(parents=True, exist_ok=True)
init_db()


def utc_now_iso() -> str:
    """Return a compact, timezone-aware UTC ISO 8601 timestamp."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

FILES = {
    "estate": "北京楼盘字典.xlsx",
    "unit": "北京楼盘-单元.xlsx",
    "sale": "售房数据导入模版.xlsx",
    "rent": "租房数据导入模版 .xlsx",
}
RULE_VERSION = "1.3.2"
MANUAL_ESTATE_NAME_SIMILARITY = 0.75
TASKS: dict[str, dict] = {}
DOWNLOADS: dict[str, Path] = {}


def task_object_prefix(task: dict) -> str:
    """Keep each user's MinIO/OSS artifacts under a stable account prefix."""
    return f"housing-cleaner/users/{task['username']}/{task['id']}"
LOCK = threading.RLock()

SYNONYMS = {
    "城区": ["行政区", "城区", "区域", "所属城区"], "商圈": ["片区", "商圈", "板块"],
    "小区": ["小区", "楼盘", "项目名称", "社区"], "栋幢": ["座栋", "栋幢", "楼栋", "栋号"],
    "房号": ["房号", "门牌号", "室号"], "面积": ["建筑面积", "建面", "面积", "面积㎡"],
    "总价(万)": ["售价", "出售价格", "总价"], "月租金": ["租价", "租金", "月租", "出租价格"],
    "业主姓名": ["业主", "房东", "产权人"], "业主联系方式": ["电话", "手机号", "联系方式", "业主电话"],
    "录入人": ["录入人姓名", "录入员工", "录入人员"], "维护人": ["维护人姓名", "维护员工", "维护人员"],
    "等级": ["等级", "房源等级"],
}
# 工号和部门代码不再无条件清空：只有用户明确映射且源值非空时才写入。
# 未映射字段仍保持模板空值，系统不会推测或生成任何代码。
SYSTEM_BLANK = re.compile(r"(?!)")
TEXT_FIELD = re.compile(r"(编号|电话|联系方式|工号|代码)$")

def jload(path: Path, default):
    if path == RULES_FILE:
        try:
            legacy_default = json.loads(path.read_text("utf-8")) if path.is_file() else default
        except Exception:
            legacy_default = default
        return load_setting("cleaning_rules", legacy_default)
    try: return json.loads(path.read_text("utf-8"))
    except Exception: return default

def jsave(path: Path, obj):
    if path == RULES_FILE:
        save_setting("cleaning_rules", obj)
        return
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), "utf-8")

def is_managed_path(path: Path) -> bool:
    resolved = path.resolve()
    return any(root.resolve() == resolved or root.resolve() in resolved.parents for root in (ROOT, DATA))

def register_download(path: Path):
    token=uuid.uuid4().hex
    registry=jload(DOWNLOADS_FILE,{})
    registry[token]=str(path.resolve())
    jsave(DOWNLOADS_FILE,registry)
    DOWNLOADS[token]=path.resolve()
    return token

def resolve_download(token):
    fp=DOWNLOADS.get(token)
    if fp: return fp
    raw=jload(DOWNLOADS_FILE,{}).get(token)
    if raw:
        fp=Path(raw).resolve()
        if is_managed_path(fp):
            DOWNLOADS[token]=fp
            return fp
    return None

def get_task(task_id):
    task=TASKS.get(task_id)
    if task is None:
        raise ValueError("当前批次已因工具重启而失效，请返回首页重新创建批次")
    return task

def norm(v, compact=False):
    s = unicodedata.normalize("NFKC", str(v or "")).strip().replace("\r", "").replace("\n", "")
    s = s.casefold()
    if compact:
        s = re.sub(r"[（(][^）)]*[）)]", "", s)
        s = re.sub(r"[\s·•,，.。\-_—/\\#号座栋幢楼]", "", s)
    return s

def aux_header(v): return re.sub(r"[（(][^）)]*[）)]", "", norm(v)).strip()

def clean_import_value(value):
    if isinstance(value,str): return re.sub(r"^'+\s*","",value.strip())
    return value

def parse_layout(value):
    text=unicodedata.normalize("NFKC",str(value or "")).strip()
    if not text: return {}
    cn={"零":0,"〇":0,"一":1,"二":2,"两":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"十":10}
    result={}
    for amount,label in re.findall(r"(\d+|[零〇一二两三四五六七八九十]+)\s*(房|室|厅|厨|卫|阳台)",text):
        if amount.isdigit(): number=int(amount)
        elif amount in cn: number=cn[amount]
        elif amount.startswith("十"): number=10+cn.get(amount[1:],0)
        elif amount.endswith("十"): number=cn.get(amount[:-1],0)*10
        else: number=cn.get(amount[0],0)*10+cn.get(amount[1:],0)
        field="室" if label=="房" else label
        result[field]=number
    return result

def file_status():
    return [{"key": k, "name": n, "exists": (RESOURCES/n).exists(), "size": (RESOURCES/n).stat().st_size if (RESOURCES/n).exists() else 0,
             "mtime": (RESOURCES/n).stat().st_mtime if (RESOURCES/n).exists() else None} for k,n in FILES.items()]

def template_info(kind):
    p = RESOURCES / FILES[kind]
    wb = openpyxl.load_workbook(p, read_only=True, data_only=False)
    if "房源" not in wb.sheetnames: raise ValueError(f"模板 {p.name} 缺少‘房源’工作表")
    ws = wb["房源"]
    headers = [str(c.value).strip() if c.value is not None else "" for c in ws[1]]
    if not all(headers): raise ValueError("模板表头包含空列")
    return {"path": p, "headers": headers, "signature": hashlib.sha256(("|".join(headers)+str(p.stat().st_mtime_ns)).encode()).hexdigest()}

def detect_header(rows):
    best = (0, -1)
    for i,row in enumerate(rows[:30]):
        vals = [str(x).strip() for x in row if x not in (None, "")]
        unique = len(set(vals)); textish = sum(any(ch.isalpha() or '\u4e00' <= ch <= '\u9fff' for ch in x) for x in vals)
        score = unique * 2 + textish - max(0, len(vals)-unique)*3
        if len(vals) >= 2 and score > best[1]: best = (i, score)
    return best[0]

def csv_rows(path):
    raw = path.read_bytes(); encoding = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try: text = raw.decode(enc); encoding = enc; break
        except UnicodeDecodeError: pass
    if encoding is None: raise ValueError("无法识别 CSV 编码")
    sample = text[:65536]
    try: dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|，")
    except csv.Error: dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    return rows, encoding, dialect.delimiter

def convert_xls(path):
    target = path.with_suffix(".xlsx")
    soffice = shutil.which("soffice")
    if soffice:
        subprocess.run([soffice,"--headless","--convert-to","xlsx","--outdir",str(path.parent),str(path)], check=True, timeout=120)
        return target
    raise ValueError("旧版 XLS 需要本机安装 LibreOffice；请另存为 XLSX 后重试")

def inspect_upload(path, progress=None):
    ext = path.suffix.lower(); sheets=[]
    if ext == ".csv":
        rows, enc, delim = csv_rows(path); hi=detect_header(rows); width=max((len(r) for r in rows), default=0)
        sheets.append({"name":"CSV", "hidden":False, "rows":max(0,len(rows)-hi-1), "cols":width, "headerRow":hi+1,
                       "preview":[list(map(str,r[:20])) for r in rows[:5]], "encoding":enc, "delimiter":delim})
    else:
        if ext == ".xls": path=convert_xls(path)
        sheets=inspect_xlsx(path, detect_header, progress)
    return path, sheets

def read_table(path, sheet, header_row):
    if path.suffix.lower()==".csv":
        all_rows,_,_=csv_rows(path); row_iter=iter(all_rows)
    else:
        wb=openpyxl.load_workbook(path, read_only=True, data_only=True); ws=wb[sheet]; row_iter=ws.iter_rows(values_only=True)
    for _ in range(header_row-1): next(row_iter,None)
    header_values=next(row_iter,())
    raw=["" if x is None else str(x).strip() for x in header_values]
    while raw and raw[-1]=="": raw.pop()
    seen={}; headers=[]
    for i,h in enumerate(raw):
        h=h or f"未命名列{i+1}"; seen[h]=seen.get(h,0)+1; headers.append(h if seen[h]==1 else f"{h}_{seen[h]}")
    data=[]; blank_run=0; seen_data=False
    for rn,row in enumerate(row_iter, start=header_row+1):
        vals=[clean_import_value(v) for v in row[:len(headers)]]+[None]*max(0,len(headers)-len(row))
        if any(v not in (None,"") for v in vals):
            data.append({"_row":rn, **dict(zip(headers,vals))}); blank_run=0; seen_data=True
        elif seen_data:
            blank_run+=1
            if blank_run>=500: break
    return headers,data

def mapping_suggestions(headers, target, rows, source_key):
    rules=jload(RULES_FILE, {"mappings":{},"estates":{},"buildings":{},"units":{}})
    saved=rules.get("mappings",{}).get(source_key,{})
    syn={norm(x):k for k,vals in SYNONYMS.items() for x in vals}
    out=[]
    for h in headers:
        nh=norm(h); ah=aux_header(h); suggestion=""; confidence=0; reason="需人工选择"
        if h in target: suggestion=h; confidence=1; reason="字段名完全一致"
        elif nh in syn and syn[nh] in target: suggestion=syn[nh]; confidence=.98; reason="同义词完全匹配"
        elif h in saved and saved[h] in target: suggestion=saved[h]; confidence=.97; reason="已确认来源映射"
        elif ah in [norm(x) for x in target]: suggestion=target[[norm(x) for x in target].index(ah)]; confidence=.9; reason="去除单位后匹配"
        else:
            scored=sorted(((SequenceMatcher(None,ah,norm(x)).ratio(),x) for x in target),reverse=True)
            if scored and scored[0][0]>=.55: confidence,suggestion=scored[0]; reason="名称相似，仅供建议"
        samples=[]
        for r in rows:
            if r.get(h) not in (None,""):
                samples.append(str(r.get(h)))
                if len(samples)>=5: break
        out.append({"source":h,"target":suggestion,"confidence":round(confidence,2),"reason":reason,"samples":samples})
    return out

def resource_signature(path):
    stat=path.stat()
    return str(path.resolve()),stat.st_mtime_ns,stat.st_size

@lru_cache(maxsize=4)
def _load_estate_rows(signature):
    path=Path(signature[0]); wb=openpyxl.load_workbook(path,read_only=True,data_only=True); ws=wb[wb.sheetnames[0]]
    # WPS 导出的字典有时会把实际使用区域错误地写成 A1，需流式扫描到工作表末尾。
    if ws.calculate_dimension() == "A1:A1": ws.reset_dimensions()
    rows=ws.iter_rows(values_only=True); heads=[str(x or "").strip() for x in next(rows)]; ix={h:i for i,h in enumerate(heads)}
    estate_ix=ix.get("楼盘",ix.get("小区"))
    required=("别名","行政区","商圈","期名")
    if estate_ix is None or any(key not in ix for key in required):
        raise ValueError(f"楼盘字典 {path.name} 缺少必要列：楼盘或小区、别名、行政区、商圈、期名")
    result=[]
    for r in rows:
        r=tuple(r)+(None,)*max(0,len(heads)-len(r))
        if not r[estate_ix]: continue
        result.append(tuple("" if r[index] is None else str(r[index]).strip() for index in (estate_ix,ix["别名"],ix["行政区"],ix["商圈"],ix["期名"])))
    return tuple(result)

def load_estates():
    rows=_load_estate_rows(resource_signature(RESOURCES/FILES["estate"]))
    return [dict(zip(("楼盘","别名","行政区","商圈","期名"),row)) for row in rows]

def task_dictionary_snapshot(task):
    """Pin the effective dictionary when an API cleaning batch first checks it."""
    if not task.get("managed_dictionary"):
        # Keep standalone file tools and their existing raw-loader contract.
        return {"estates":load_estates(),"unit_catalog":load_unit_catalog()}
    snapshot=task.get("_dictionary_snapshot")
    if snapshot is None:
        from .dictionary_service import dictionary_snapshot
        snapshot=dictionary_snapshot(version=task.get("dictionary_version"))
        task["_dictionary_snapshot"]=snapshot
        task["dictionary_version"]=snapshot["version"]
    return snapshot

def dictionary_version_metadata(task):
    snapshot=task.get("_dictionary_snapshot",{})
    return {key:snapshot[key] for key in ("version","sourceVersion","sourceId","aliasRevision") if key in snapshot}

def estate_output_name(estate):
    """模板小区名使用楼盘+期名；楼盘名中的（一区）/（一期）保留文字但去掉括号。"""
    base=str(estate.get("楼盘") or "").strip()
    phase=str(estate.get("期名") or "").strip()
    base=re.sub(r"[（(]\s*((?:第?[一二三四五六七八九十百零〇两\d]+期)|(?:[一二三四五六七八九十百零〇两\d]+区))\s*[）)]",r"\1",base)
    if not phase or norm(base,True).endswith(norm(phase,True)): return base
    return base+phase

def estate_candidate_id(estate):
    if estate.get("candidate_id"): return estate["candidate_id"]
    identity="\x1f".join(norm(estate.get(key,""),True) for key in ("楼盘","期名","行政区","商圈"))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]

def prepare_estate(estate):
    prepared={**estate}
    prepared["match_name"]=estate_output_name(prepared)
    prepared["candidate_id"]=estate_candidate_id(prepared)
    return prepared

def estate_match_names(estate):
    names={str(estate.get("楼盘") or "").strip(),estate_output_name(estate)}
    phase=str(estate.get("期名") or "").strip()
    for alias_name in re.split(r"[,，、;/；|]",str(estate.get("别名") or "")):
        alias_name=alias_name.strip()
        if not alias_name: continue
        names.add(alias_name)
        if phase and not norm(alias_name,True).endswith(norm(phase,True)): names.add(alias_name+phase)
    return {x for x in names if x}

def estate_norm(value, compact=False):
    # 小区名里的（一区）/（一期）参与匹配，只忽略括号本身。
    text=re.sub(r"[（）()]","",str(value or ""))
    zone_map={"一":"A","二":"B","两":"B","三":"C","四":"D","五":"E","六":"F","七":"G","八":"H","九":"I","十":"J"}
    def zone_repl(match):
        token=match.group(1).upper()
        if token.isdigit() and 1<=int(token)<=26: token=chr(64+int(token))
        else: token=zone_map.get(token,token)
        return token+"区"
    text=re.sub(r"(?<![A-Za-z0-9一二两三四五六七八九十])([A-Za-z]|\d{1,2}|[一二两三四五六七八九十])区",zone_repl,text,flags=re.I)
    return norm(text,compact)

def phase_hint(value):
    text=unicodedata.normalize("NFKC",str(value or ""))
    match=re.search(r"(?<![A-Za-z0-9一二两三四五六七八九十])([A-Za-z]|\d{1,2}|[一二两三四五六七八九十])区",text,re.I)
    if not match: return ""
    return estate_norm(match.group(0),False).upper()

def community_decision_key(raw_community, raw_building=""):
    hint=phase_hint(raw_community) or phase_hint(raw_building)
    raw=str(raw_community or "").strip(); building=str(raw_building or "").strip()
    if building: raw+="｜原始栋座："+building
    if hint: raw+="｜期名提示："+hint
    return raw

def unique_estates(items):
    unique={}
    for estate in items:
        prepared=estate if estate.get("candidate_id") and estate.get("match_name") else prepare_estate(estate)
        unique.setdefault(prepared["candidate_id"],prepared)
    return list(unique.values())

def rule_candidate_value(value):
    if isinstance(value,dict): return value.get("candidateId") or value.get("outputName") or ""
    return str(value or "")

def resolve_estate_candidate(candidates, choice):
    value=rule_candidate_value(choice)
    if not value: return None
    direct=[candidate for candidate in candidates if candidate.get("candidate_id")==value or candidate.get("match_name")==value]
    if len(direct)==1: return direct[0]
    legacy=[candidate for candidate in candidates if candidate.get("楼盘")==value]
    return legacy[0] if len(legacy)==1 else None

def candidate_for_building(candidate, raw_building, catalog):
    compatibility=estate_building_compatibility(candidate,raw_building,catalog)
    return {**candidate,"buildingState":compatibility["state"],"matchedBuildings":compatibility["matchedBuildings"],"buildingPhases":compatibility["phases"]}

def estate_candidate_district_conflict(review, candidate):
    source_districts=review.get("sourceDistricts", ())
    district=estate_candidate_names.district_label(candidate.get("行政区"))
    return bool(district and source_districts and any(source != district for source in source_districts))

def group_estate_reviews(reviews):
    groups={}
    for review in reviews:
        group_key=estate_norm(review.get("raw",""),True) or "__empty_community__"
        group=groups.setdefault(group_key,{"key":group_key,"raw":review.get("raw","") or "","rawVariants":set(),"rows":set(),"sourceDistricts":set(),"buildings":[],"candidateMap":{}})
        group["rawVariants"].add(review.get("raw","") or "")
        group["rows"].update(review.get("rows",[]))
        group["sourceDistricts"].update(review.get("sourceDistricts",()))
        child={"key":review["key"],"rawBuilding":review.get("rawBuilding","") or "","rows":review.get("rows",[]),"candidateIds":[candidate["candidate_id"] for candidate in review.get("candidates",[])]}
        group["buildings"].append(child)
        for candidate in review.get("candidates",[]):
            summary=group["candidateMap"].setdefault(candidate["candidate_id"],{
                "id":candidate["candidate_id"],"outputName":candidate["match_name"],"estate":candidate["楼盘"],"phase":candidate.get("期名",""),"district":candidate.get("行政区",""),"businessArea":candidate.get("商圈",""),"score":candidate.get("score",0),"compatibleBuildingKeys":[],"uniqueBuildingKeys":[],"unknownBuildingKeys":[],
            })
            summary["score"]=max(summary["score"],candidate.get("score",0))
            summary["districtConflict"]=summary.get("districtConflict",False) or estate_candidate_district_conflict(review,candidate)
            summary["reviewNameMatch"]=summary.get("reviewNameMatch",False) or candidate.get("reviewNameMatch",False)
            state=candidate.get("buildingState","unknown")
            if state in ("unique","compatible"): summary["compatibleBuildingKeys"].append(review["key"])
            if state=="unique": summary["uniqueBuildingKeys"].append(review["key"])
            if state=="unknown": summary["unknownBuildingKeys"].append(review["key"])
    result=[]
    for group in groups.values():
        building_keys=[item["key"] for item in group["buildings"]]
        candidates=[]
        for candidate in group.pop("candidateMap").values():
            candidate["coverageCount"]=len(candidate["compatibleBuildingKeys"])
            candidate["uniqueCoverageCount"]=len(candidate["uniqueBuildingKeys"])
            candidate["conflictCount"]=candidate["coverageCount"]-candidate["uniqueCoverageCount"]
            candidate["canApplyAll"]=not candidate["districtConflict"] and bool(building_keys) and set(candidate["uniqueBuildingKeys"])==set(building_keys)
            candidate["canApplyCompatible"]=not candidate["districtConflict"] and bool(candidate["compatibleBuildingKeys"])
            candidates.append(candidate)
        group["rawVariants"]=sorted(group["rawVariants"])
        group["rows"]=sorted(group["rows"])
        group["sourceDistricts"]=sorted(group["sourceDistricts"])
        group["buildingCount"]=len(group["buildings"])
        group["unresolvedCount"]=len(group["buildings"])
        group["candidates"]=sorted(candidates,key=lambda item:(not item.pop("reviewNameMatch"),item["districtConflict"],not item["canApplyAll"],-item["coverageCount"],-item["uniqueCoverageCount"],-item["score"],item["outputName"],item["id"]))
        result.append(group)
    return result

def building_courtyard_prefixes(buildings):
    prefixes=set()
    for building in buildings:
        m=re.match(r"^(.+?号院)",str(building or "").strip())
        if m: prefixes.add(m.group(1))
    return prefixes

def community_building_prefix(raw_community, estate, unit_index, catalog=None):
    """仅当小区尾部的“几号院”确实出现在该楼盘栋座字典中时才拆出。"""
    buildings=phase_building_index(estate,catalog) if catalog is not None and estate.get("stable_id") else unit_index.get(estate.get("楼盘",""),{})
    for prefix in sorted(building_courtyard_prefixes(buildings),key=len,reverse=True):
        for estate_name in estate_match_names(estate):
            if estate_norm(estate_name+prefix,True)==estate_norm(raw_community,True): return prefix
    return ""

def merge_building_prefix(prefix, raw_building):
    prefix=str(prefix or "").strip(); raw_building=str(raw_building or "").strip()
    if not prefix: return raw_building
    if not raw_building: return prefix
    if estate_norm(raw_building,True).startswith(estate_norm(prefix,True)): return raw_building
    return prefix+raw_building

def building_decision_key(estate, raw_building):
    key=estate_output_name(estate)+"|"+str(raw_building or "").strip()
    return key+"|"+estate["stable_id"] if estate.get("stable_id") else key

def estate_review(task, progress=None):
    new_units=task.get("kind")=="sale" and task.get("unit_rules_version")==unit_rules.VERSION
    def match_norm(value, compact=False):
        return estate_norm(unit_rules.phase_numbers(value) if new_units else value, compact)
    def match_hint(value):
        return phase_hint(unit_rules.phase_numbers(value) if new_units else value)
    def report(stage, completed, total):
        if progress: progress(stage,completed,total)

    report("正在加载楼盘字典",0,1)
    dictionary=task_dictionary_snapshot(task)
    if task.get("review_memory"):
        task["memory_usage"]={}; task["memory_conflicts"]={}
    mapping=task["mapping"]; rows=task["rows"]; estates=[prepare_estate(estate) for estate in dictionary["estates"]]; unit_catalog=dictionary["unit_catalog"]; unit_index=unit_catalog["by_estate"]; rules=jload(RULES_FILE,{})
    src_by_target={}
    for src,tgts in mapping.items():
        for t in (tgts if isinstance(tgts,list) else [tgts]):
            if t and t!="__ignore__": src_by_target.setdefault(t,[]).append(src)
    community_src=src_by_target.get("小区",[])
    building_src=src_by_target.get("栋幢",[])
    district_src=src_by_target.get("城区",[])
    if not community_src: return [], [{"type":"小区没有映射字段","count":len(rows)}]

    # 名称、别名和院号组合只准备一次，后续各栋座共享这份只读名称索引。
    exact={}; compact={}; review_names={}; name_profiles=[]; courtyard_prefixes={}; prefix_by_names={}; building_identities={}
    def names_key(estate):
        return estate.get("stable_id",""),estate["楼盘"],estate.get("期名",""),estate.get("别名","")
    for e in estates:
        base_names=estate_match_names(e)
        district=estate_candidate_names.district_label(e.get("行政区"))
        for name in base_names:
            review_name=estate_candidate_names.review_name(name,district)
            if review_name:
                review_names.setdefault(match_norm(review_name,True),[]).append(e)
        prefix_identity=e.get("stable_id") or e["楼盘"]
        if prefix_identity not in courtyard_prefixes:
            buildings=phase_building_index(e,unit_catalog) if e.get("stable_id") else unit_index.get(e["楼盘"],{})
            courtyard_prefixes[prefix_identity]=sorted(building_courtyard_prefixes(buildings),key=len,reverse=True)
        names=set(base_names); prefix_lookup={}
        for prefix in courtyard_prefixes[prefix_identity]:
            for name in base_names:
                combined=name+prefix
                names.add(combined)
                prefix_lookup.setdefault(match_norm(combined,True),prefix)
        prefix_by_names[names_key(e)]=prefix_lookup
        building_identities[names_key(e)]=e.get("stable_id") or (match_norm(e["楼盘"],True),match_norm(e.get("期名",""),True))
        normalized_names=set()
        for name in names:
            name_exact=match_norm(name); name_compact=match_norm(name,True)
            exact.setdefault(name_exact,[]).append(e); compact.setdefault(name_compact,[]).append(e)
            normalized_names.add(name_compact)
        name_profiles.append((e,normalized_names))
    exact={name:unique_estates(items) for name,items in exact.items()}
    compact={name:unique_estates(items) for name,items in compact.items()}

    def prefix_for(raw_name, estate):
        return prefix_by_names[names_key(estate)].get(raw_name,"")

    @lru_cache(maxsize=64)
    def recalled_names(raw_name, match_name):
        # 缓存键必须包含两种实际比较文本：栋座分区提示会改变 match_name。
        # 缓存仅属于本次检查且有上限，不会跨任务或字典版本残留。
        related=[]; fuzzy=[]; similar=[]; score_by_name={}
        texts=(raw_name,) if raw_name==match_name else (raw_name,match_name)
        for estate,names in name_profiles:
            for name in names:
                if name not in score_by_name:
                    score_by_name[name]=max(SequenceMatcher(None,text,name).ratio() for text in texts)
            score=max(score_by_name[name] for name in names)
            item=(estate,round(score,3))
            if raw_name and score>=MANUAL_ESTATE_NAME_SIMILARITY: similar.append(item)
            if raw_name and any(raw_name in name for name in names): related.append(item)
            elif score>=.35: fuzzy.append(item)
        return related,fuzzy,similar

    @lru_cache(maxsize=256)
    def saved_candidate_for(choice):
        return resolve_estate_candidate(estates,choice)

    report("正在加载楼盘字典",1,1)
    report("正在整理楼盘与栋座",0,len(rows))
    groups={}
    for r in rows:
        raw=" ".join(str(r.get(s) or "").strip() for s in community_src).strip()
        raw_build=" ".join(str(r.get(s) or "").strip() for s in building_src).strip()
        key=community_decision_key(raw,raw_build); hint=match_hint(raw) or match_hint(raw_build)
        group=groups.setdefault(key,{"raw":raw,"rawBuilding":raw_build,"hint":hint,"buildings":set(),"rows":[],"sourceDistricts":set()})
        group["rows"].append(r["_row"])
        group["sourceDistricts"].update(filter(None,(estate_candidate_names.district_label(r.get(field)) for field in district_src)))
        if raw_build: group["buildings"].add(raw_build)
    report("正在整理楼盘与栋座",len(rows),len(rows))
    reviews=[]; auto={}
    saved={} if task.get("memory_scoped") else rules.get("estates",{})
    report("正在检查楼盘",0,len(groups))
    last_progress=time.monotonic()
    for completed,(key,group) in enumerate(groups.items(),1):
        raw=group["raw"]; raw_build=group["rawBuilding"]; hint=group["hint"]; rownums=group["rows"]; raw_buildings=sorted(group["buildings"])
        raw_name=match_norm(raw,True)
        match_text=raw if not hint or match_hint(raw) else raw+hint
        # 栋座兼容性不能随小区名称缓存；同一小区的不同栋座可能属于不同期。
        building_states={}
        def with_building(candidate):
            identity=building_identities[names_key(candidate)]
            if identity not in building_states:
                state=estate_building_compatibility(candidate,raw_build,unit_catalog)
                if new_units and raw_build:
                    own=(unit_catalog.get("by_identity",{}).get(candidate["stable_id"],{}) if candidate.get("stable_id")
                         else unit_catalog["by_estate_phase"].get((estate_norm(candidate["楼盘"],True),estate_norm(candidate.get("期名",""),True)),{}))
                    strict=unit_rules.matching_buildings(raw_build,own,candidate.get("期名",""))
                    state={**state,"state":state["state"] if strict and state["state"]=="unique" else "compatible" if strict else "incompatible","matchedBuildings":strict}
                building_states[identity]=state
            state=building_states[identity]
            return {**candidate,"buildingState":state["state"],"matchedBuildings":state["matchedBuildings"],"buildingPhases":state["phases"]}

        found=[]; method=""; conf=0
        from . import review_memory
        remembered=review_memory.lookup(task,"estate",key)
        if remembered:
            candidate=next((e for e in estates if e.get("stable_id")==remembered["estateId"]),None)
            if candidate:
                found=[candidate]; method="已复用历史确认"; conf=1
                review_memory.used(task,remembered,rownums)
        saved_exact=key in saved; saved_choice=saved.get(key,saved.get(raw,""))
        if saved_choice:
            saved_candidate=saved_candidate_for(rule_candidate_value(saved_choice))
            if saved_candidate:
                saved_state=with_building(saved_candidate)["buildingState"]
                if saved_exact or not raw_build or saved_state=="unique": found=[saved_candidate]; method="已确认栋座规则" if saved_exact else "已确认规则"; conf=1
        exact_found=exact.get(match_norm(match_text),[])
        compact_found=compact.get(match_norm(match_text,True),[])
        if not found and len(exact_found)==1:
            state=with_building(exact_found[0])["buildingState"]
            if state!="incompatible": found=exact_found; method="楼盘加期名精确匹配" if not hint else "名称与栋座联合唯一匹配"; conf=1
        if not found and len(compact_found)==1:
            state=with_building(compact_found[0])["buildingState"]
            if state!="incompatible": found=compact_found; method="去除无意义差异后匹配" if not hint else "名称与栋座联合唯一匹配"; conf=.99
        name_candidates=exact_found or compact_found
        if not found and raw_build and name_candidates:
            unique_by_building=[candidate for candidate in name_candidates if with_building(candidate)["buildingState"]=="unique"]
            if len(unique_by_building)==1: found=unique_by_building; method="栋座唯一对应期名"; conf=1
        if "estate:"+key in task.get("memory_conflicts",{}): found=[]
        if found:
            prefix=prefix_for(raw_name,found[0])
            auto[key]={"estate":found[0],"method":method,"confidence":conf,"community_building_prefix":prefix}
        else:
            scored_candidates=[]
            source_candidates=name_candidates
            if source_candidates:
                scored_candidates=[{**candidate,"score":1.0} for candidate in source_candidates]
            source_districts=group["sourceDistricts"]
            source_district=next(iter(source_districts)) if len(source_districts)==1 else ""
            review_name=match_norm(estate_candidate_names.review_name(raw,source_district),True)
            normalized_matches=review_names.get(review_name,())
            # 小区后缀和区县括注仅用于补充人工候选，不进入任何自动确认分支。
            existing_ids={candidate["candidate_id"] for candidate in source_candidates}
            scored_candidates.extend({**candidate,"score":1.0,"reviewNameMatch":True}
                                     for candidate in normalized_matches if candidate["candidate_id"] not in existing_ids)
            # 同名但栋座不覆盖时仍需召回相关楼盘，精确名称不能截断人工审核候选。
            if not source_candidates or (raw_build and all(with_building(e)["buildingState"]=="incompatible" for e in source_candidates)):
                recall_name=review_name if normalized_matches and not source_candidates else raw_name
                related,fuzzy,similar_names=recalled_names(recall_name,match_norm(match_text,True))
                # 只有名称召回复用；模糊候选的栋座优先排序仍按当前栋座重新计算。
                if related:
                    recalled=related
                else:
                    recalled=sorted(fuzzy,key=lambda item:(with_building(item[0])["buildingState"] not in ("unique","compatible"),-item[1],item[0]["candidate_id"]))[:8]
                scored_candidates.extend({**estate,"score":score} for estate,score in recalled)
                scored_candidates.extend({**estate,"score":score} for estate,score in similar_names)
            candidates=[]
            for candidate in unique_estates(scored_candidates):
                prefix=prefix_for(raw_name,candidate)
                candidates.append({**with_building(candidate),"community_building_prefix":prefix})
            rank={"unique":0,"compatible":1,"unknown":2,"incompatible":3}
            candidates=sorted(candidates,key=lambda candidate:(rank.get(candidate["buildingState"],4),-candidate["score"],candidate["match_name"]))
            reviews.append({"key":key,"raw":raw,"rawBuilding":raw_build,"phaseHint":hint,"buildings":raw_buildings,"rows":rownums,"candidates":candidates,"selected":"","selectionMethod":"","sourceDistricts":sorted(source_districts)})
        now=time.monotonic()
        if completed==len(groups) or now-last_progress>=.1:
            report("正在检查楼盘",completed,len(groups)); last_progress=now
    grouped_reviews=group_estate_reviews(reviews)
    task["estate_auto"]=auto; task["estate_reviews"]=reviews; task["estate_review_groups"]=grouped_reviews
    from .review_memory import flush_usage
    flush_usage(task)
    report("楼盘检查完成",len(groups),len(groups))
    return grouped_reviews, []


def estate_group_reviews(task, group_key):
    reviews=[review for review in task.get("estate_reviews",[]) if (estate_norm(review.get("raw",""),True) or "__empty_community__")==group_key]
    if not reviews: raise ValueError("小区审核组不存在，请重新检查楼盘")
    return reviews


def dictionary_candidate_reviews(reviews, estates, catalog):
    """为检索结果计算逐栋兼容性，不更改选择和已确认规则。"""
    result=[]
    for review in reviews:
        candidates=[]
        for estate in estates:
            prefix=community_building_prefix(review["raw"],estate,catalog["by_estate"],catalog)
            candidates.append({**candidate_for_building(estate,review.get("rawBuilding",""),catalog),"community_building_prefix":prefix})
        result.append({**review,"candidates":candidates})
    return result


def search_estate_dictionary(task, group_key, query, page=1, page_size=20):
    reviews=estate_group_reviews(task,group_key)
    needle=estate_norm(query,True)
    if not needle: return {"items":[],"total":0,"page":page,"pageSize":page_size}
    dictionary=task_dictionary_snapshot(task)
    estates=[]
    for estate in unique_estates(dictionary["estates"]):
        names=[estate_norm(name,True) for name in estate_match_names(estate)]
        if any(needle in name for name in names):
            estates.append({**estate,"score":1.0 if needle in names else .5})
    groups=group_estate_reviews(dictionary_candidate_reviews(reviews,estates,dictionary["unit_catalog"]))
    candidates=groups[0]["candidates"]
    start=(page-1)*page_size
    return {"items":candidates[start:start+page_size],"total":len(candidates),"page":page,"pageSize":page_size}


def add_estate_dictionary_candidate(task, group_key, candidate_id):
    reviews=estate_group_reviews(task,group_key)
    dictionary=task_dictionary_snapshot(task)
    estate=next((item for item in unique_estates(dictionary["estates"]) if item["candidate_id"]==candidate_id),None)
    if estate is None: raise ValueError("楼盘字典候选无效")
    prepared=dictionary_candidate_reviews(reviews,[{**estate,"score":0.0}],dictionary["unit_catalog"])
    for review,extra in zip(reviews,prepared):
        if not any(item["candidate_id"]==candidate_id for item in review["candidates"]):
            review["candidates"].extend(extra["candidates"])
    task["estate_review_groups"]=group_estate_reviews(task["estate_reviews"])
    return next(group for group in task["estate_review_groups"] if group["key"]==group_key)

def stable_grade(seed): return ["A类","B类","C类"][int(hashlib.sha256(seed.encode("utf-8")).hexdigest(),16)%3]

def numeric_core(v):
    s=unicodedata.normalize("NFKC",str("" if v is None else v)); cn={"零":"0","〇":"0","一":"1","二":"2","三":"3","四":"4","五":"5","六":"6","七":"7","八":"8","九":"9"}
    for a,b in cn.items(): s=s.replace(a,b)
    m=re.search(r"\d+",s)
    return str(int(m.group())) if m else ""

def building_core(v):
    s=unicodedata.normalize("NFKC",str("" if v is None else v)); cn={"零":"0","〇":"0","一":"1","二":"2","三":"3","四":"4","五":"5","六":"6","七":"7","八":"8","九":"9"}
    for a,b in cn.items(): s=s.replace(a,b)
    building_numbers=re.findall(r"(\d+)\s*号?\s*(?:楼|栋|座|幢)",s)
    if building_numbers: return str(int(building_numbers[-1]))
    numbers=re.findall(r"\d+",s)
    return str(int(numbers[-1])) if numbers else ""

def suggest_building_name(value, suffix="号楼"):
    """只规范可明确识别的单栋名称，不从地址、房号或范围中截取楼号。"""
    raw=unicodedata.normalize("NFKC",str(value if value is not None else "")).strip()
    number=r"(?:[0-9]+[A-Za-z]?|[A-Za-z]+(?:-?[0-9]+)?|[零〇一二三四五六七八九十百两]+)"
    prefix=r"(?:(?:[A-Za-z0-9一二三四五六七八九十东西南北中]+区|[0-9]+号院)\s*)*"
    match=re.fullmatch(rf"({prefix})({number})\s*(?:号楼|号栋|号幢|号座|栋|幢|座|楼|号|#)?",raw)
    if not match: return ""
    identifier=match.group(2)
    if identifier.isascii() and identifier.isdigit():
        identifier=identifier.lstrip("0") or "0"
    return re.sub(r"\s+","",match.group(1))+identifier+suffix

def building_style_reference(buildings, source):
    """格式参考必须来自同一期名字典；混合或未知写法不按多数强选。"""
    values=sorted(set(buildings),key=lambda value:(building_core(value).zfill(8),value))
    styles=set()
    for value in values:
        if not suggest_building_name(value):
            styles.add(None)
            continue
        match=re.search(r"(号楼|号栋|号幢|号座|栋|幢|座|楼|号|#)$",unicodedata.normalize("NFKC",value).strip())
        styles.add(match.group(1) if match else "")
    examples=values[:3]
    if values and len(styles)==1 and None not in styles:
        suffix=next(iter(styles))
        basis=f"参考{source}的 {len(values)} 个栋座（{'、'.join(examples)}），建议使用 XX{suffix}"
    else:
        suffix="号楼"
        reason="暂无同楼盘同一期名的栋座参考" if not values else "参考栋座写法混杂或无法明确识别"
        basis=reason+"，暂按 XX号楼建议，可手动修改"
    return {"suffix":suffix,"basis":basis,"examples":examples}

def matching_buildings(raw_building, buildings):
    raw=str(raw_building or "").strip()
    if not raw: return []
    exact=[building for building in buildings if norm(building)==norm(raw)]
    if exact: return exact
    raw_core=building_core(raw)
    # 核心数字不能吞掉 A/B 座、分区或院号等身份信息。
    def compatible_identity(building):
        if not suggest_building_name(raw) or not suggest_building_name(building): return False
        if re.search(r"[A-Za-z区院十百]",raw+building):
            suggestion=suggest_building_name(raw)
            return bool(suggestion and norm(suggestion)==norm(suggest_building_name(building)))
        return bool(raw_core and building_core(building)==raw_core)
    return [building for building in buildings if compatible_identity(building)]

@lru_cache(maxsize=4)
def _load_unit_catalog(signature):
    path=Path(signature[0]); wb=openpyxl.load_workbook(path,read_only=True,data_only=True); ws=wb[wb.sheetnames[0]]
    # 同上：WPS 可能把 dimensions 写成 A1，导致 read_only 模式只返回表头。
    if ws.calculate_dimension() == "A1:A1": ws.reset_dimensions()
    rows=ws.iter_rows(values_only=True)
    heads=[str(x or "").strip() for x in next(rows)]; ix={h:i for i,h in enumerate(heads)}
    required=("楼盘","座栋","单元")
    if any(key not in ix for key in required):
        raise ValueError(f"单元楼盘字典 {path.name} 缺少必要列：楼盘、座栋、单元")
    by_estate_norm={}; by_estate_phase={}; phases_by_estate={}; phase_labels={}; estate_labels={}
    for r in rows:
        r=tuple(r)+(None,)*max(0,len(heads)-len(r))
        estate=str(r[ix["楼盘"]] or "").strip(); phase=str(r[ix.get("期名")] or "").strip() if "期名" in ix else ""; building=str(r[ix["座栋"]] or "").strip(); unit=str(r[ix["单元"]] or "").strip()
        if not estate or not building: continue
        estate_key=estate_norm(estate,True); phase_key=estate_norm(phase,True)
        estate_labels.setdefault(estate_key,estate)
        by_estate_norm.setdefault(estate_key,{}).setdefault(building,set()).add(unit)
        by_estate_phase.setdefault((estate_key,phase_key),{}).setdefault(building,set()).add(unit)
        phases_by_estate.setdefault(estate_key,{}).setdefault(phase_key,set()).add(building)
        if phase_key: phase_labels.setdefault(estate_key,{})[phase_key]=phase
    by_estate={label:by_estate_norm[estate_key] for estate_key,label in estate_labels.items()}
    return {"by_estate":by_estate,"by_estate_norm":by_estate_norm,"by_estate_phase":by_estate_phase,"phases_by_estate":phases_by_estate,"phase_labels":phase_labels}

def load_unit_catalog():
    return _load_unit_catalog(resource_signature(RESOURCES/FILES["unit"]))

def load_unit_index():
    return load_unit_catalog()["by_estate"]

def phase_building_index(estate, catalog=None):
    catalog=catalog or load_unit_catalog(); estate_key=estate_norm(estate.get("楼盘",""),True); phase_key=estate_norm(estate.get("期名",""),True)
    if estate.get("stable_id") and "by_identity" in catalog:
        return catalog["by_identity"].get(estate["stable_id"],{})
    phase_index=catalog["by_estate_phase"].get((estate_key,phase_key),{})
    return phase_index or catalog["by_estate_norm"].get(estate_key,{})

def estate_building_compatibility(estate, raw_building, catalog=None):
    raw=str(raw_building or "").strip()
    if not raw: return {"state":"unknown","matchedBuildings":[],"phases":[]}
    catalog=catalog or load_unit_catalog(); estate_key=estate_norm(estate.get("楼盘",""),True); phase_key=estate_norm(estate.get("期名",""),True)
    if estate.get("stable_id") and "by_identity" in catalog:
        phase_buildings=catalog["by_identity"].get(estate["stable_id"],{})
        matches=matching_buildings(raw,phase_buildings)
        if not matches: return {"state":"incompatible" if phase_buildings else "unknown","matchedBuildings":[],"phases":[]}
        # Only strictly related estate records contribute phase ambiguity.
        compatible=set()
        identity=(estate.get("楼盘"),estate.get("行政区"),estate.get("商圈"))
        for sibling in catalog.get("identity_groups",{}).get(identity,catalog.get("identity_estates",[])):
            if (sibling.get("楼盘"),sibling.get("行政区"),sibling.get("商圈"))!=(estate.get("楼盘"),estate.get("行政区"),estate.get("商圈")): continue
            if sibling.get("期名") and matching_buildings(raw,catalog["by_identity"].get(sibling["stable_id"],{})):
                compatible.add(sibling["期名"])
        phase=str(estate.get("期名") or "")
        state="unique" if (not compatible or compatible=={phase}) else "compatible" if phase else "unknown"
        return {"state":state,"matchedBuildings":matches,"phases":sorted(compatible)}
    base_buildings=catalog["by_estate_norm"].get(estate_key,{})
    base_matches=matching_buildings(raw,base_buildings)
    if not base_matches: return {"state":"incompatible","matchedBuildings":[],"phases":[]}
    compatible_phases=set()
    for candidate_phase,buildings in catalog["phases_by_estate"].get(estate_key,{}).items():
        if candidate_phase and matching_buildings(raw,buildings): compatible_phases.add(candidate_phase)
    phase_names=[catalog["phase_labels"].get(estate_key,{}).get(item,item) for item in sorted(compatible_phases)]
    if not phase_key:
        state="unique" if not compatible_phases else "unknown"
        return {"state":state,"matchedBuildings":base_matches,"phases":phase_names}
    phase_buildings=catalog["by_estate_phase"].get((estate_key,phase_key),{})
    phase_matches=matching_buildings(raw,phase_buildings)
    if not phase_matches:
        state="unknown" if not compatible_phases else "incompatible"
        return {"state":state,"matchedBuildings":base_matches,"phases":phase_names}
    state="unique" if compatible_phases=={phase_key} else "compatible"
    return {"state":state,"matchedBuildings":phase_matches,"phases":phase_names}

SELECTION_METHODS={"manual","batch-all","batch-compatible","batch-manual"}

def selection_method_label(value):
    return {"manual":"人工确认","batch-all":"批量确认全部","batch-compatible":"批量确认兼容栋座","batch-manual":"批量人工确认楼盘"}.get(value,"人工确认")

def apply_estate_selections(task, selected=None, selection_methods=None):
    selected=selected or {}; selection_methods=selection_methods or {}; reviews=task.get("estate_reviews",[])
    review_by_key={review["key"]:review for review in reviews}
    known_aliases=set(review_by_key)|{review.get("raw","") for review in reviews}
    unknown=[key for key,value in selected.items() if value and key not in known_aliases]
    if unknown: raise ValueError("存在无效的小区审核项")
    provisional={}
    for review in reviews:
        key=review["key"]; choice=selected.get(key,selected.get(review.get("raw",""),review.get("selected","")))
        if not choice:
            provisional[key]=(None,"manual")
            continue
        candidate=resolve_estate_candidate(review.get("candidates",[]),choice)
        if candidate is None: raise ValueError(f"小区审核候选无效：{review.get('raw','')} {review.get('rawBuilding','')}")
        method=selection_methods.get(key,selection_methods.get(review.get("raw",""),"manual"))
        if method not in SELECTION_METHODS: raise ValueError("小区审核确认方式无效")
        if method != "manual" and estate_candidate_district_conflict(review,candidate):
            raise ValueError("候选与原表行政区不符，需逐栋核实")
        if method=="batch-compatible" and candidate.get("buildingState") not in ("unique","compatible"):
            raise ValueError("批量操作包含不兼容栋座")
        provisional[key]=(candidate,method)
    for group in task.get("estate_review_groups",[]):
        summaries={candidate["id"]:candidate for candidate in group.get("candidates",[])}
        for key in [building["key"] for building in group.get("buildings",[])]:
            candidate,method=provisional.get(key,(None,"manual"))
            if candidate is None or method!="batch-all": continue
            summary=summaries.get(candidate["candidate_id"])
            if summary is None or not summary.get("canApplyAll"): raise ValueError("该候选不满足一键匹配全部的安全条件")
            expected={building["key"] for building in group.get("buildings",[])}
            selected_all={item_key for item_key,(item_candidate,item_method) in provisional.items() if item_candidate and item_candidate["candidate_id"]==candidate["candidate_id"] and item_method=="batch-all"}
            if not expected.issubset(selected_all): raise ValueError("一键匹配全部必须覆盖该小区的所有栋座")
    changed=any(review.get("selected", "") != (provisional[review["key"]][0]["candidate_id"] if provisional[review["key"]][0] else "") for review in reviews)
    if changed:
        from .role_service import invalidate_review
        invalidate_review(task, manual=True)
    if changed and task.get("unit_rules_version"):
        from .unit_service import invalidate
        invalidate(task)
    for review in reviews:
        candidate,method=provisional[review["key"]]
        review["selected"]=candidate["candidate_id"] if candidate else ""
        review["selectionMethod"]=method if candidate else ""

def confirmed_estates(task, selected=None, selection_methods=None):
    if selected is not None: apply_estate_selections(task,selected,selection_methods)
    decisions=dict(task.get("estate_auto",{}))
    for rv in task.get("estate_reviews",[]):
        candidate=resolve_estate_candidate(rv.get("candidates",[]),rv.get("selected",""))
        if candidate:
            decisions[rv.get("key",rv["raw"])]= {"estate":candidate,"method":selection_method_label(rv.get("selectionMethod","manual")),"confidence":1,"community_building_prefix":candidate.get("community_building_prefix","")}
    return decisions

def building_review(task, estate_selected, selection_methods=None):
    decisions=confirmed_estates(task,estate_selected,selection_methods); catalog=task_dictionary_snapshot(task)["unit_catalog"]; src_by_target={}
    for src,tgts in task["mapping"].items():
        for t in (tgts if isinstance(tgts,list) else [tgts]):
            if t and t!="__ignore__": src_by_target.setdefault(t,[]).append(src)
    community_sources=src_by_target.get("小区",[]); building_sources=src_by_target.get("栋幢",[]); groups={}
    for row in task["rows"]:
        raw_build=" ".join(str(row.get(s) or "").strip() for s in building_sources).strip()
        raw_comm=" ".join(str(row.get(s) or "").strip() for s in community_sources).strip(); decision=decisions.get(community_decision_key(raw_comm,raw_build),decisions.get(raw_comm))
        if decision and (raw_build or building_sources):
            estate_info=decision["estate"]; estate=estate_info["楼盘"]; display=estate_output_name(estate_info); raw_build=merge_building_prefix(decision.get("community_building_prefix"),raw_build); groups.setdefault((estate,display,estate_info.get("期名",""),estate_info.get("stable_id",""),raw_build),[]).append(row["_row"])
        elif decision and decision.get("community_building_prefix"):
            estate_info=decision["estate"]; estate=estate_info["楼盘"]; display=estate_output_name(estate_info); raw_build=decision["community_building_prefix"]; groups.setdefault((estate,display,estate_info.get("期名",""),estate_info.get("stable_id",""),raw_build),[]).append(row["_row"])
    previous={item["key"]:item for item in task.get("building_reviews",[])}
    # 样式参考使用严格的楼盘/期名范围，不能复用匹配索引的跨期回退。
    style_catalogs={}; covered={}
    for estate,display,phase,stable_id,raw in groups:
        identity=(estate,display,phase,stable_id)
        if identity not in style_catalogs:
            style_catalogs[identity]=catalog["by_identity"].get(stable_id,{}) if stable_id and "by_identity" in catalog else catalog["by_estate_phase"].get((estate_norm(estate,True),estate_norm(phase,True)),{})
        dictionary=style_catalogs[identity]
        matches=matching_buildings(raw,dictionary)
        review_key=building_decision_key({"楼盘":estate,"期名":phase,"stable_id":stable_id},raw)
        saved=previous.get(review_key,previous.get(display+"|"+raw,{}))
        if saved.get("selectionKind")=="dictionary" and saved.get("selected") in dictionary:
            covered.setdefault(identity,set()).add(saved["selected"])
        elif len(matches)==1:
            covered.setdefault(identity,set()).add(matches[0])
    styles={identity:building_style_reference(covered.get(identity) or dictionary,"本批次同楼盘同一期名已覆盖" if covered.get(identity) else "同楼盘同一期名字典") for identity,dictionary in style_catalogs.items()}
    reviews=[]
    for (estate,display,phase,stable_id,raw),rownums in groups.items():
        if task.get("unit_rules_version"):
            buildings=list(style_catalogs[(estate,display,phase,stable_id)])
            candidates=unit_rules.matching_buildings(raw,buildings,phase)
        else:
            buildings=list(phase_building_index({"楼盘":estate,"期名":phase,"stable_id":stable_id},catalog))
            candidates=matching_buildings(raw,buildings)
        review_key=building_decision_key({"楼盘":estate,"期名":phase,"stable_id":stable_id},raw)
        saved=previous.get(review_key,previous.get(display+"|"+raw,{}))
        from . import review_memory
        memory_key=review_memory.building_key(task,review_key,rownums) if task.get("review_memory") else review_key
        remembered=review_memory.lookup(task,"building",memory_key)
        if remembered and not saved:
            saved={"selectionKind":remembered["mode"],"selected":remembered["value"],"confirmed":True,"memoryId":remembered["id"]}
            review_memory.used(task,remembered,rownums)
        saved_custom=saved.get("selectionKind")=="custom" and saved.get("confirmed") and bool(saved.get("selected"))
        saved_unmatched=saved.get("selectionKind")=="unmatched" and saved.get("confirmed")
        if len(candidates)==1 and not (saved_custom or saved_unmatched) and "building:"+memory_key not in task.get("memory_conflicts",{}): continue
        allow_custom=not candidates or bool(saved_custom)
        if not candidates:
            candidates=[b for _,b in sorted(((SequenceMatcher(None,norm(raw,True),norm(b,True)).ratio(),b) for b in buildings),reverse=True)[:8]]
        style=styles[(estate,display,phase,stable_id)]
        item={"key":review_key,"estateId":stable_id,"estate":display,"base_estate":estate,"raw":raw,"rows":rownums,"candidates":candidates,"reason":"已暂不匹配" if saved_unmatched else "栋座未覆盖，待确认" if allow_custom else "多个候选，待确认","suggested":suggest_building_name(raw,style["suffix"]) if allow_custom else "","suggestionBasis":style["basis"] if allow_custom else "","allowCustom":allow_custom,"selected":"","selectionKind":"","confirmed":False}
        mode=saved.get("selectionKind") or ("dictionary" if saved.get("selected") else "")
        if (mode=="custom" and allow_custom and saved.get("selected")) or (mode=="dictionary" and saved.get("selected") in candidates) or mode=="unmatched":
            item.update(selected=saved.get("selected",""),selectionKind=mode,confirmed=True,**({"memoryId":saved["memoryId"],"reason":"已复用历史确认（字典未覆盖）" if mode=="custom" else "已复用历史确认"} if saved.get("memoryId") else {}))
        reviews.append(item)
    task["building_reviews"]=reviews
    from .review_memory import flush_usage
    flush_usage(task)
    return reviews

def confirm_buildings(task, selected, selection_kinds=None):
    """验证整批后再写入，避免部分更新以及把建议误当作已确认结果。"""
    selection_kinds=selection_kinds or {}
    reviews={item["key"]:item for item in task.get("building_reviews",[])}
    if (set(selected)|set(selection_kinds))-set(reviews): raise ValueError("栋座审核项无效，请重新加载审核")
    updates=[]
    for key,item in reviews.items():
        if key not in selected and key not in selection_kinds:
            continue  # 兼容旧客户端；已有确认不能被缺失字段清空。
        value=selected.get(key,"").strip()
        mode=selection_kinds.get(key) or ("dictionary" if value else "unmatched")
        if mode not in ("dictionary","custom","unmatched"): raise ValueError("栋座确认方式无效")
        if mode=="dictionary" and value not in item["candidates"]: raise ValueError("栋座候选无效")
        if mode=="custom":
            if not item.get("allowCustom"): raise ValueError("仅字典未覆盖栋座允许手工填写")
            if not value: raise ValueError("请填写最终栋座，或选择暂不匹配")
            if len(value)>100 or any(unicodedata.category(c)=="Cc" for c in value): raise ValueError("栋座须为不超过100字的单行文本")
        if mode=="unmatched": value=""
        updates.append((item,value,mode))
    changed=any(item.get("selected")!=value or item.get("selectionKind")!=mode or not item.get("confirmed") for item,value,mode in updates)
    if changed:
        from .role_service import invalidate_review
        invalidate_review(task, manual=True)
    if task.get("unit_rules_version") and changed:
        from .unit_service import invalidate
        invalidate(task)
    for item,value,mode in updates:
        if item.get("memoryId") and (item.get("selected")!=value or item.get("selectionKind")!=mode):
            task.get("memory_usage",{}).pop(item.pop("memoryId"),None)
        item.update(selected=value,selectionKind=mode,confirmed=True)

def save_rules(task):
    rules=jload(RULES_FILE,{"mappings":{},"estates":{},"buildings":{},"units":{}})
    rules.setdefault("mappings",{})[task["source_key"]]=task["mapping"]
    for x in ([] if task.get("memory_scoped") else task.get("estate_reviews",[])):
        candidate=resolve_estate_candidate(x.get("candidates",[]),x.get("selected",""))
        if candidate: rules.setdefault("estates",{})[x.get("key",x["raw"])]= {"candidateId":candidate["candidate_id"],"outputName":candidate["match_name"],"selectionMethod":x.get("selectionMethod","manual")}
    for x in ([] if task.get("memory_scoped") else task.get("building_reviews",[])):
        if x.get("selected") and x.get("selectionKind")!="custom": rules.setdefault("buildings",{})[x["key"]]=x["selected"]
    jsave(RULES_FILE,rules)

def rule_snapshot(task):
    """生成随历史报告保存的规则快照，保证报告可复核且不依赖当前 rules.json。"""
    from . import unit_service, review_memory
    estate_rules=[]
    for key, decision in task.get("estate_auto", {}).items():
        estate=decision.get("estate", {})
        estate_rules.append({
            "原始键": key,
            "标准小区": estate_output_name(estate),
            "匹配方式": decision.get("method", ""),
            "置信度": decision.get("confidence", 0),
            "是否人工确认": decision.get("method") == "人工确认",
        })
    for review in task.get("estate_reviews", []):
        candidate=resolve_estate_candidate(review.get("candidates",[]),review.get("selected",""))
        if candidate:
            estate_rules.append({
                "原始键": review.get("key", review.get("raw", "")),
                "原始小区": review.get("raw", ""),
                "原始栋座": review.get("rawBuilding", ""),
                "标准小区": candidate["match_name"],
                "候选ID": candidate["candidate_id"],
                "匹配方式": selection_method_label(review.get("selectionMethod","manual")),
                "置信度": 1,
                "是否人工确认": True,
                "影响行数": len(review.get("rows",[])),
            })
    building_rules=[
        {
            "原始键": review.get("key", ""),
            "原始栋座": review.get("raw", ""),
            "规范化建议": review.get("suggested", ""),
            "建议依据": review.get("suggestionBasis", ""),
            "标准栋座": review.get("selected", ""),
            "确认方式": "人工确认（字典未覆盖）" if review.get("selectionKind")=="custom" else "暂不匹配" if review.get("selectionKind")=="unmatched" else "字典候选确认",
            "字典匹配": review.get("selectionKind", "dictionary")=="dictionary",
            "影响行数": len(review.get("rows",[])),
            "是否人工确认": True,
        }
        for review in task.get("building_reviews", [])
        if review.get("confirmed") or review.get("selected")
    ]
    return {
        "确认记忆": review_memory.snapshot(task),
        "版本": RULE_VERSION,
        "楼盘字典版本": dictionary_version_metadata(task),
        "来源结构": task.get("source_key", ""),
        "字段映射": task.get("mapping", {}),
        "小区匹配": estate_rules,
        "栋座匹配": building_rules,
        **({"单元规则": unit_service.snapshot(task)} if task.get("unit_rules_version") else {}),
    }

def build_output(task, clean_only=False, *, prepare_roles=False):
    from . import unit_service
    new_units=unit_service.enabled(task)
    if not prepare_roles and new_units and clean_only in task.get("unit_exports", {}):
        baseline=task["unit_exports"][clean_only]
        if task.get("last_export") is not baseline:
            task["last_export"]=baseline
            task["role_source"]=task.get("role_sources",{}).get(clean_only)
            for key in ("role_state","role_analysis","role_receipts","role_export"):
                task.pop(key,None)
        return baseline
    if new_units:
        if "building_reviews" not in task:
            building_review(task, {})
        unit_service.analyze(task)
    kind=task["kind"]; info=template_info(kind); original_sig=task["template_signature"]
    if info["signature"]!=original_sig: raise ValueError("模板在任务开始后发生变化，请新建任务并重新确认字段")
    wb=openpyxl.load_workbook(info["path"]); ws=wb["房源"]
    if ws.max_row>=2: ws.delete_rows(2,ws.max_row-1)
    template_headers=info["headers"]
    headers=template_headers+["未匹配原因"]
    reason_col=len(headers)
    ws.cell(1,reason_col).value="未匹配原因"
    if reason_col>1:
        source_header=ws.cell(1,reason_col-1); reason_header=ws.cell(1,reason_col)
        if source_header.has_style: reason_header._style=copy(source_header._style)
    ws.column_dimensions[openpyxl.utils.get_column_letter(reason_col)].width=36
    src_by_target={}
    for s,ts in task["mapping"].items():
        for t in (ts if isinstance(ts,list) else [ts]):
            if t and t!="__ignore__": src_by_target.setdefault(t,[]).append(s)
    decisions=confirmed_estates(task)
    building_manual={x["key"]:x for x in task.get("building_reviews",[])}
    audit=[]; exceptions=[]; output=[]; now=utc_now_iso(); unit_catalog=task_dictionary_snapshot(task)["unit_catalog"]
    community_sources=src_by_target.get("小区",[])
    role_source_rows=[]
    for source in task["rows"]:
        record={h:"" for h in headers}
        for target,sources in src_by_target.items():
            if target not in record or SYSTEM_BLANK.search(target): continue
            values=[source.get(s) for s in sources if source.get(s) not in (None,"")]
            if values: record[target]=" ".join(str(v) for v in values)
        layout_source=next((source.get(name) for name in source if aux_header(name) in ("房型","户型","居室","房屋户型") and source.get(name) not in (None,"")),"")
        layout=parse_layout(layout_source)
        for field,value in layout.items():
            if field not in record: continue
            current=str(record.get(field) or "").strip()
            if current and not re.search(r"[房室厅厨卫阳台]",current): continue
            if current!=str(value):
                audit.append({"原始行号":source["_row"],"房源编号":record.get("房源编号",""),"字段名称":field,"原始值":current or layout_source,"最终值":value,"使用的规则":"房型拆分","字典来源":"原始房型字段","匹配依据":layout_source,"置信度":1,"是否人工确认":False,"操作时间":now,"规则版本":RULE_VERSION})
            record[field]=value
        raw_comm=" ".join(str(source.get(s) or "").strip() for s in community_sources).strip()
        source_build=" ".join(str(source.get(s) or "").strip() for s in src_by_target.get("栋幢",[])).strip()
        decision=decisions.get(community_decision_key(raw_comm,source_build),decisions.get(raw_comm)); blocking=[]
        if decision:
            e=decision["estate"]
            estate_values={"小区":estate_output_name(e),"城区":e["行政区"],"商圈":e["商圈"]}
            for field,final_value in estate_values.items():
                if field in record and record[field]!=final_value:
                    audit.append({"原始行号":source["_row"],"房源编号":record.get("房源编号",""),"字段名称":field,"原始值":record[field],"最终值":final_value,"使用的规则":decision["method"],"字典来源":FILES["estate"],"匹配依据":raw_comm,"置信度":decision["confidence"],"是否人工确认":decision["method"]=="人工确认","操作时间":now,"规则版本":RULE_VERSION})
                    record[field]=final_value
            if new_units:
                unit=unit_service.row_result(task,source["_row"])
                blocking.extend(unit["buildingIssues"])
                blocking.extend(unit["issues"])
                if unit["building"]:
                    previous=record.get("栋幢","")
                    record["栋幢"]=unit["building"]
                    if previous!=record["栋幢"]:
                        audit.append({"原始行号":source["_row"],"房源编号":record.get("房源编号",""),"字段名称":"栋幢","原始值":previous,"最终值":record["栋幢"],"使用的规则":"已确认栋座","字典来源":FILES["unit"],"匹配依据":unit["rawBuilding"],"是否人工确认":unit["buildingConfirmed"],"操作时间":now,"规则版本":unit_rules.VERSION})
                record["单元"]=unit["final"]
            else:
                buildings=phase_building_index(e,unit_catalog); original_build=str(record.get("栋幢") or "").strip(); raw_build=merge_building_prefix(decision.get("community_building_prefix"),original_build); chosen_build=""
                if raw_build!=original_build:
                    audit.append({"原始行号":source["_row"],"房源编号":record.get("房源编号",""),"字段名称":"栋幢","原始值":original_build,"最终值":raw_build,"使用的规则":"从小区名拆分几号院","字典来源":FILES["unit"],"匹配依据":raw_comm,"置信度":1,"是否人工确认":False,"操作时间":now,"规则版本":RULE_VERSION})
                    record["栋幢"]=raw_build
                review=building_manual.get(building_decision_key(e,raw_build),building_manual.get(e["楼盘"]+"|"+raw_build,{}))
                manual_build=review.get("selected","")
                custom=review.get("selectionKind")=="custom" and review.get("confirmed") and review.get("allowCustom") and bool(manual_build)
                candidates=matching_buildings(raw_build,buildings)
                if custom: chosen_build=manual_build
                elif manual_build in buildings: chosen_build=manual_build
                elif raw_build and len(candidates)==1: chosen_build=candidates[0]
                elif raw_build and len(candidates)>1: blocking.append("栋座存在多个冲突候选")
                elif raw_build or review: blocking.append("栋座无法确认")
                if chosen_build:
                    if record.get("栋幢")!=chosen_build or custom:
                        audit.append({"原始行号":source["_row"],"房源编号":record.get("房源编号",""),"字段名称":"栋幢","原始值":record.get("栋幢",""),"最终值":chosen_build,"使用的规则":"人工确认（字典未覆盖）" if custom else "栋座人工确认" if manual_build else "楼盘内唯一栋座规范","字典来源":"人工填写，非字典匹配" if custom else FILES["unit"],"匹配依据":raw_build if custom else building_core(raw_build),"置信度":None if custom else 1,"是否人工确认":bool(manual_build),"操作时间":now,"规则版本":RULE_VERSION})
                        record["栋幢"]=chosen_build
                    raw_unit=str(record.get("单元") or "").strip(); units=buildings.get(chosen_build,set()) if not custom else set()
                    unit_values=sorted({str(u).strip() for u in units if str("" if u is None else u).strip()})
                    zero_only=len(unit_values)==1 and numeric_core(unit_values[0])=="0"
                    exact_unit=[u for u in units if norm(u)==norm(raw_unit)]; core_unit=[u for u in units if numeric_core(u) and numeric_core(u)==numeric_core(raw_unit)]; uc=exact_unit or core_unit
                    if zero_only or (raw_unit and len(uc)==1):
                        chosen_unit=unit_values[0] if zero_only else uc[0]
                        if record.get("单元")!=chosen_unit:
                            audit.append({"原始行号":source["_row"],"房源编号":record.get("房源编号",""),"字段名称":"单元","原始值":record.get("单元",""),"最终值":chosen_unit,"使用的规则":"栋座仅有零单元" if zero_only else "楼盘栋座内唯一单元规范","字典来源":FILES["unit"],"匹配依据":numeric_core(raw_unit),"置信度":1,"是否人工确认":False,"操作时间":now,"规则版本":RULE_VERSION})
                            record["单元"]=chosen_unit
                    elif raw_unit and len(uc)>1: blocking.append("单元存在多个冲突候选")
                    elif raw_unit: blocking.append("栋座字典未覆盖，单元未核验" if custom else "单元无法确认")
        else:
            blocking.append("楼盘无法确认")
            if new_units:
                unit=unit_service.row_result(task,source["_row"])
                record["单元"]=unit["final"]
                blocking.extend(unit["issues"])
        if new_units:
            audit.append({"原始行号":source["_row"],"房源编号":record.get("房源编号",""),"字段名称":"单元","原始值":unit["rawUnit"],"规范值":unit["normalized"],"最终值":unit["final"],"使用的规则":unit["rule"],"字典来源":FILES["unit"],"匹配依据":unit["basis"],"楼盘ID":unit["estateId"],"期名":unit["phase"],"栋座":unit["building"],"字典版本":dictionary_version_metadata(task),"源单元集合":unit["sourceUnits"],"源单元数量":unit["sourceUnitCount"],"未知单元数量":unit["unknownCount"],"字典覆盖":unit["coverage"],"核验状态":unit["status"],"格式状态":unit["formatStatus"],"是否人工确认":unit.get("confirmed",False),"确认人":unit.get("actor",""),"确认时间":unit.get("confirmedAt",""),"人工依据":unit.get("evidence",""),"操作时间":now,"规则版本":unit_rules.VERSION,"单元问题":unit["issues"],"证据组":unit["key"]})
        price="总价(万)" if kind=="sale" else "月租金"
        if record.get(price) in (None,""): blocking.append(f"完全缺失{price}")
        if new_units:
            source_issues=next((source.get(name) for name in source if aux_header(name)=="未匹配原因"), "")
            blocking.extend(unit_rules.retained_source_issues(source_issues))
        record["委托日期"]=task["entrust_date"]
        seed=str(record.get("房源编号") or "".join(str(record.get(x) or "") for x in ("小区","栋幢","单元","房号","业主联系方式")))
        if record.get("等级") in (None,""):
            assigned_grade=stable_grade(seed); record["等级"]=assigned_grade
            audit.append({"原始行号":source["_row"],"房源编号":record.get("房源编号",""),"字段名称":"等级","原始值":"","最终值":assigned_grade,"使用的规则":"缺失等级自动分配","字典来源":"系统规则","匹配依据":seed,"置信度":1,"是否人工确认":False,"操作时间":now,"规则版本":RULE_VERSION})
        for h in headers:
            if SYSTEM_BLANK.search(h): record[h]=""
        record["未匹配原因"]="；".join(dict.fromkeys(blocking))
        if blocking: exceptions.append({"原始行号":source["_row"],"房源编号":record.get("房源编号",""),"原始状态":next((source.get(s) for s in source if "状态" in s),""),"异常":record["未匹配原因"]})
        if not clean_only or not blocking:
            output.append(record)
            role_source_rows.append({**record, "_row":source["_row"]})
    for ri,rec in enumerate(output,2):
        for ci,h in enumerate(headers,1):
            cell=ws.cell(ri,ci); val=rec[h]
            if h=="委托日期":
                try: cell.value=datetime.strptime(val,"%Y-%m-%d").date(); cell.number_format="yyyy-mm-dd"
                except: cell.value=val
            else: cell.value=val
            if TEXT_FIELD.search(h): cell.number_format="@"
            if h=="未匹配原因": cell.alignment=copy(cell.alignment); cell.alignment=cell.alignment.copy(wrap_text=True,vertical="top")
        if ri>2:
            for ci in range(1,len(headers)+1):
                src=ws.cell(2,ci); dst=ws.cell(ri,ci)
                if src.has_style:
                    dst._style=copy(src._style); dst.number_format=src.number_format if not TEXT_FIELD.search(headers[ci-1]) else "@"
    stamp=datetime.now().strftime("%Y%m%d_%H%M%S"); prefix="售房" if kind=="sale" else "租房"
    outdir=OUTPUTS/task["id"]
    mode_suffix=("_无异常" if clean_only else "_全部") if new_units else ""
    outpath=outdir/f"{prefix}清洗导入_{stamp}{mode_suffix}.xlsx"
    if not prepare_roles:
        outdir.mkdir(parents=True,exist_ok=True); wb.save(outpath)
    report={
        "原始文件名": task["original_name"],
        "类型": "出售" if kind=="sale" else "出租",
        "任务开始时间": task["started"],
        "委托日期": task["entrust_date"],
        "原始记录数": len(task["rows"]),
        "最终输出记录数": len(output),
        "阻断异常数量": len(exceptions),
        "审计记录数": len(audit),
        "规则版本": RULE_VERSION,
        "楼盘字典版本": dictionary_version_metadata(task),
        "完成时间": utc_now_iso(),
        "清洗规则": rule_snapshot(task),
        "异常详情": exceptions,
        "审计记录": audit,
    }
    if new_units:
        report["单元核验统计"]=unit_service.summary(task)
        report["单元统计依据"]={key:{"源行号":value["rows"],"单元集合":sorted(value["units"]),"未知数量":value["unknown"]} for key,value in task["unit_analysis"]["stats"].items()}
    if prepare_roles:
        # Review result only: no cloud output, historical report or upload cleanup.
        stream=io.BytesIO(); wb.save(stream); wb.close()
        task["role_source"]={"id":task["id"],"kind":kind,"sheet":task.get("sheet","房源"),
            "headers":headers,"rows":role_source_rows,"mapping":{h:h for h in headers}}
        task["role_prepared"]={"book":stream.getvalue(),"report":report}
        return {"ready":True}
    storage = get_storage()
    artifacts = {}
    output_url = None
    download_url = None
    output_object_key = None
    if storage is not None:
        if task.get("source_artifact"):
            artifacts["原始上传文件"] = task["source_artifact"]
        artifact_paths = [outpath]
        for artifact_path in artifact_paths:
            if artifact_path.exists():
                object_key = f"{task_object_prefix(task)}/{artifact_path.name}"
                artifacts[artifact_path.name] = storage.upload_file(artifact_path, object_key)
        report["OSS文件"] = artifacts
        output_info = artifacts[outpath.name]
        output_url = str(output_info["url"])
        output_object_key = str(output_info["objectKey"])
        shutil.rmtree(outdir)
        source_path = task.get("source_path")
        if source_path and Path(source_path).exists():
            Path(source_path).unlink()
        if task.get("path") and Path(task["path"]) != Path(source_path or "") and Path(task["path"]).exists():
            Path(task["path"]).unlink()
        download_id = None
        output_file = None
    else:
        if new_units:
            source_path=task.get("source_path") or task.get("path")
            if source_path and Path(source_path).is_file():
                archive=outdir/"source"/Path(task.get("original_name") or source_path).name
                archive.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(source_path,archive)
                report["原始上传文件"]={"本地路径":str(archive)}
        (outdir / "清洗报告.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        download_id = register_download(outpath)
        try:
            output_file = str(outpath.relative_to(ROOT))
        except ValueError:
            output_file = str(outpath)

    # Uploads are isolated under data/uploads/<task_id>/; remove the
    # temporary task directory after export in both local and OSS modes.
    task_upload_dir = UPLOADS / task["id"]
    if task_upload_dir.is_dir():
        shutil.rmtree(task_upload_dir, ignore_errors=True)

    source_info = task.get("source_artifact") or {}
    report_id = save_report(
        int(task["user_id"]),
        task["id"],
        kind,
        report,
        output_file,
        len(audit),
        str(source_info.get("url")) if source_info.get("url") else None,
        str(source_info.get("objectKey")) if source_info.get("objectKey") else None,
        output_url,
        output_object_key,
    )
    download_url = f"/api/reports/{report_id}/download"
    # The role step starts from the completed cleaning result, including its
    # filtered row set. It never modifies or regenerates the baseline artifact.
    task["role_source"]={"id":task["id"],"kind":kind,"sheet":task.get("sheet","房源"),
        "headers":headers,"rows":role_source_rows,"mapping":{h:h for h in headers}}
    for key in ("role_state","role_analysis","role_receipts","role_export"):
        task.pop(key,None)
    task["last_export"]={"file":output_file,"downloadId":download_id,"ossUrl":output_url,"downloadUrl":download_url,"ossObjectKey":output_object_key,"artifacts":artifacts,"report":report,"audit":len(audit),"exceptions":exceptions}
    if new_units:
        task.setdefault("unit_exports",{})[clean_only]=task["last_export"]
        task.setdefault("role_sources",{})[clean_only]=task["role_source"]
    return task["last_export"]

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): print("[%s] %s"%(self.log_date_time_string(),fmt%args))
    def send_json(self,obj,status=200):
        body=json.dumps(obj,ensure_ascii=False,default=str).encode(); self.send_response(status); self.send_header("Content-Type","application/json; charset=utf-8"); self.send_header("Content-Length",str(len(body))); self.end_headers(); self.wfile.write(body)
    def body(self):
        n=int(self.headers.get("Content-Length",0)); return json.loads(self.rfile.read(n) or b"{}")
    def do_GET(self):
        path=urlparse(self.path).path
        if path=="/api/status": return self.send_json({"files":file_status(),"tasks":len(TASKS)})
        if path.startswith("/download/"):
            token=path[len("/download/"):]
            fp=resolve_download(token)
            if fp is None:
                rel=unquote(token); fp=(ROOT/rel).resolve()
                if ROOT.resolve() not in fp.parents:
                    self.send_response(302); self.send_header("Location","/?download=invalid"); self.end_headers(); return
                if not fp.exists():
                    parent=fp.parent; stamp=re.search(r"(\d{8}_\d{6})\.xlsx$",fp.name,re.I)
                    matches=list(parent.glob(f"*{stamp.group(1)}.xlsx")) if stamp and parent.exists() else []
                    if len(matches)==1: fp=matches[0].resolve()
            if not fp.exists():
                self.send_response(302); self.send_header("Location","/?download=missing"); self.end_headers(); return
            from urllib.parse import quote
            data=fp.read_bytes(); self.send_response(200); self.send_header("Content-Type","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"); self.send_header("Content-Disposition",f"attachment; filename*=UTF-8''{quote(fp.name)}"); self.send_header("Content-Length",str(len(data))); self.end_headers(); return self.wfile.write(data)
        fp=STATIC/("index.html" if path=="/" else path.lstrip("/"))
        if fp.exists():
            data=fp.read_bytes(); mime="text/html" if fp.suffix==".html" else "text/css" if fp.suffix==".css" else "application/javascript"
            self.send_response(200); self.send_header("Content-Type",mime+"; charset=utf-8"); self.send_header("Cache-Control","no-store, max-age=0"); self.send_header("Content-Length",str(len(data))); self.end_headers(); return self.wfile.write(data)
        self.send_error(404)
    def do_POST(self):
        try:
            path=urlparse(self.path).path
            if path=="/api/task":
                b=self.body(); kind=b.get("kind"); missing=[x["name"] for x in file_status() if not x["exists"]]
                if missing: raise ValueError("缺少基础文件："+"、".join(missing))
                if kind not in ("sale","rent"): raise ValueError("请先选择出售或出租")
                info=template_info(kind); tid=uuid.uuid4().hex[:12]; TASKS[tid]={"id":tid,"kind":kind,"started":utc_now_iso(),"entrust_date":str(date.today()),"template_signature":info["signature"]}
                return self.send_json({"taskId":tid,"headers":info["headers"]})
            if path=="/api/upload":
                tid=self.headers.get("X-Task-Id"); name=Path(unquote(self.headers.get("X-Filename","source.xlsx"))).name; task=get_task(tid); ext=Path(name).suffix.lower()
                if ext not in (".csv",".xls",".xlsx"): raise ValueError("仅支持 CSV、XLS、XLSX")
                task_upload_dir=UPLOADS/tid; task_upload_dir.mkdir(parents=True, exist_ok=True); fp=task_upload_dir/name; fp.write_bytes(self.rfile.read(int(self.headers.get("Content-Length",0)))); fp,sheets=inspect_upload(fp)
                task.update({"path":fp,"original_name":name,"sheets":sheets}); return self.send_json({"sheets":sheets,"received":{"name":name,"size":fp.stat().st_size,"sizeMB":round(fp.stat().st_size/1024/1024,1)}})
            if path=="/api/select-sheet":
                b=self.body(); task=get_task(b.get("taskId")); headers,rows=read_table(task["path"],b["sheet"],int(b["headerRow"])); task.update({"sheet":b["sheet"],"header_row":int(b["headerRow"]),"headers":headers,"rows":rows,"source_key":hashlib.sha256("|".join(map(norm,headers)).encode()).hexdigest()})
                target=template_info(task["kind"])["headers"]; return self.send_json({"headers":headers,"rows":len(rows),"suggestions":mapping_suggestions(headers,target,rows,task["source_key"]),"targets":target})
            if path=="/api/mapping":
                b=self.body(); task=get_task(b.get("taskId")); task["mapping"]=b["mapping"]; reviews,errors=estate_review(task); return self.send_json({"reviews":reviews,"errors":errors,"autoCount":len(task.get("estate_auto",{}))})
            if path=="/api/review":
                b=self.body(); task=get_task(b.get("taskId")); selected=b.get("selected",{})
                for rv in task.get("estate_reviews",[]): rv["selected"]=selected.get(rv.get("key",rv["raw"]),selected.get(rv["raw"],""))
                task["entrust_date"]=b.get("entrustDate",task["entrust_date"]); save_rules(task); return self.send_json({"ok":True})
            if path=="/api/building-review":
                b=self.body(); task=get_task(b.get("taskId")); reviews=building_review(task,b.get("selected",{})); return self.send_json({"reviews":reviews})
            if path=="/api/building-confirm":
                b=self.body(); task=get_task(b.get("taskId")); selected=b.get("selected",{})
                confirm_buildings(task,selected,b.get("buildingSelectionKinds",{}))
                task["entrust_date"]=b.get("entrustDate",task["entrust_date"])
                if b.get("persistRules",True): save_rules(task)
                return self.send_json({"ok":True})
            if path=="/api/export":
                b=self.body(); return self.send_json(build_output(get_task(b.get("taskId")),bool(b.get("cleanOnly"))))
            self.send_error(404)
        except Exception as e: self.send_json({"error":str(e)},400)
