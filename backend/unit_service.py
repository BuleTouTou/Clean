"""Transient per-task unit analysis, atomic review and paged evidence."""
from __future__ import annotations

import hashlib
import json
import copy
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import core, mapping_jobs, unit_rules

executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="unit-analysis")
lock = threading.RLock()
slots = threading.BoundedSemaphore(4)


def enabled(task):
    return task.get("kind") == "sale" and task.get("unit_rules_version") == unit_rules.VERSION


def invalidate(task):
    from .role_service import invalidate_review
    invalidate_review(task)
    task["unit_review_revision"] = task.get("unit_review_revision", 0) + 1
    for key in ("unit_analysis", "unit_confirmations", "unit_job", "unit_exports", "last_export"):
        task.pop(key, None)


def mapped_sources(task):
    result = {}
    for source, targets in task.get("mapping", {}).items():
        for target in targets if isinstance(targets, list) else [targets]:
            if target and target != "__ignore__":
                result.setdefault(target, []).append(source)
    return result


def mapped_value(row, sources):
    return " ".join(unit_rules.text(row.get(s)) for s in sources if row.get(s) not in (None, ""))


def building_context(task, source, sources, decisions, catalog, manuals, cache):
    raw_comm = mapped_value(source, sources.get("小区", []))
    original_build = mapped_value(source, sources.get("栋幢", []))
    key = (raw_comm, original_build)
    if key in cache:
        return cache[key]
    decision = decisions.get(core.community_decision_key(raw_comm, original_build), decisions.get(raw_comm))
    ctx = {"rawCommunity": raw_comm, "rawBuilding": original_build, "building": "", "estate": "",
           "phase": "", "estateId": "", "identity": "", "dictionaryUnits": [], "covered": False,
           "buildingConfirmed": False,
           "buildingIssues": ["楼盘无法确认"]}
    if decision:
        e = decision["estate"]
        estate_id = e.get("stable_id") or core.estate_candidate_id(e)
        buildings = (catalog["by_identity"].get(e["stable_id"], {}) if e.get("stable_id") and "by_identity" in catalog
                     else catalog["by_estate_phase"].get((core.estate_norm(e["楼盘"], True), core.estate_norm(e.get("期名", ""), True)), {}))
        raw_build = core.merge_building_prefix(decision.get("community_building_prefix"), original_build)
        review = manuals.get(core.building_decision_key(e, raw_build), {})
        candidates = unit_rules.matching_buildings(raw_build, buildings, e.get("期名", ""))
        chosen = ""
        if review.get("confirmed"):
            if review.get("selectionKind") in {"custom", "dictionary"}:
                chosen = review.get("selected", "")
        elif len(candidates) == 1:
            chosen = candidates[0]
        covered = bool(chosen and chosen in buildings and review.get("selectionKind") != "custom")
        ctx.update(estate=core.estate_output_name(e), phase=e.get("期名", ""), estateId=estate_id,
                   building=chosen, covered=covered,
                   buildingConfirmed=bool(review.get("confirmed")),
                   identity=estate_id + "\x1f" + chosen if chosen else "",
                   dictionaryUnits=sorted({unit_rules.text(v) for v in buildings.get(chosen, [])}) if covered else [],
                   buildingIssues=[] if covered else ["栋座字典未覆盖"] if chosen else ["栋座无法确认"])
    cache[key] = ctx
    return ctx


def analyze(task, progress=None):
    if not enabled(task):
        raise ValueError("当前批次使用原单元规则，请新建出售批次")
    if task.get("unit_analysis"):
        return task["unit_analysis"]
    if "building_reviews" not in task:
        raise ValueError("请先完成楼盘和栋座审核")
    catalog = core.task_dictionary_snapshot(task)["unit_catalog"]
    decisions = core.confirmed_estates(task)
    manuals = {r["key"]: r for r in task["building_reviews"]}
    sources = mapped_sources(task)
    contexts, raw_rows, stats, uncertain, cache = {}, [], {}, set(), {}
    total = len(task["rows"])
    for index, source in enumerate(task["rows"]):
        ctx = building_context(task, source, sources, decisions, catalog, manuals, cache)
        unit_values=[unit_rules.text(source.get(s)) for s in sources.get("单元", []) if source.get(s) not in (None, "")]
        raw="、".join(unit_values) if len(unit_values)>1 else "".join(unit_values)
        raw_rows.append((source["_row"], ctx, raw))
        if ctx["identity"]:
            group = stats.setdefault(ctx["identity"], {"units": set(), "unknown": 0, "rows": []})
            token = unit_rules.identity(raw)
            if token:
                group["units"].add(token)
            else:
                group["unknown"] += 1
            group["rows"].append(source["_row"])
        elif ctx["estateId"]:
            # An unresolved building might belong to an otherwise confirmed group.
            uncertain.add(ctx["estateId"])
        if progress and index % 1000 == 0:
            progress("正在统计整批栋座单元", index, total)
    groups, row_keys = {}, {}
    decision_cache = {}
    for index, (row_number, ctx, raw) in enumerate(raw_rows):
        count = stats.get(ctx["identity"], {"units": set(), "unknown": 1, "rows": []})
        unknown = count["unknown"] + int(ctx["estateId"] in uncertain)
        digest = hashlib.sha256(json.dumps([ctx["estateId"], ctx["phase"], ctx["building"], ctx["rawCommunity"],
                                           ctx["rawBuilding"], raw, ctx["dictionaryUnits"]], ensure_ascii=False).encode()).hexdigest()[:24]
        if digest not in groups:
            cache_key = (ctx["identity"], raw, tuple(ctx["dictionaryUnits"]), ctx["covered"])
            if cache_key not in decision_cache:
                decision_cache[cache_key] = unit_rules.decide(raw, ctx["dictionaryUnits"], count["units"], unknown, ctx["covered"])
            result = dict(decision_cache[cache_key])
            if task.get("memory_scoped") and unit_rules.identity(raw)=="1" and unit_rules.identity(result.get("final",""))=="0":
                result.update(final=unit_rules.formatted(raw),status="pending",rule="source-completeness-unverified",basis="拆分来源不能证明整栋单元完整，请核实",issues=["来源完整性待核实"])
            if ctx["buildingIssues"] and not ctx["building"]:
                result.update(basis="楼盘或栋座尚未唯一确认，单元仅规范写法", rule="identity-unconfirmed")
            groups[digest] = {**ctx, **result, "key": digest, "rows": [], "sourceUnits": sorted(count["units"]),
                              "sourceUnitCount": len(count["units"]), "unknownCount": unknown,
                              "sourceRows": count["rows"], "confirmed": False, "mode": "", "evidence": ""}
        groups[digest]["rows"].append(row_number)
        row_keys[row_number] = digest
        if progress and index % 1000 == 0:
            progress("正在核对单元与字典", index, total)
    analysis = {"groups": groups, "rowKeys": row_keys, "stats": stats,
                "dictionaryVersion": core.dictionary_version_metadata(task), "ruleVersion": unit_rules.VERSION}
    # Publish the full analysis only after success, so failed jobs cannot leave partial results.
    trial=dict(task)
    trial["unit_analysis"] = analysis
    trial["unit_confirmations"] = {}
    for key in ("memory_usage","memory_conflicts"):
        if key in task: trial[key]=copy.deepcopy(task[key])
    from .review_memory import apply_units
    apply_units(trial)
    for key in ("unit_analysis","unit_confirmations","memory_usage","memory_conflicts"):
        if key in trial: task[key]=trial[key]
    return analysis


def effective(task, group):
    saved = task.get("unit_confirmations", {}).get(group["key"])
    if not saved:
        return group
    mode = saved["mode"]
    issues = [] if mode in {"dictionary", "manual"} else group["issues"]
    covered = saved["value"] == "0单元" and any(unit_rules.compact(v) in unit_rules.ZERO_LABELS for v in group["dictionaryUnits"])
    covered = covered or saved["value"] in group["dictionaryUnits"]
    return {**group, **saved, "final": saved["value"], "status": "manual" if mode != "unmatched" else "unmatched",
            "coverage": "covered" if covered else "uncovered", "issues": issues,
            "rule": "manual-unit-confirmation", "basis": saved.get("evidence") or "人工选择字典候选"}


def summary(task):
    counts = Counter({"auto": 0, "manual": 0, "pending": 0, "unmatched": 0})
    analysis = task.get("unit_analysis")
    if analysis:
        for group in analysis["groups"].values():
            result = effective(task, group)
            counts[result["status"]] += len(group["rows"])
    return {"auto": counts["auto"], "manual": counts["manual"], "unverified": counts["pending"] + counts["unmatched"],
            "totalRows": sum(counts.values()), "totalGroups": len(analysis["groups"]) if analysis else 0,
            "dictionaryVersion": analysis["dictionaryVersion"] if analysis else {}, "ruleVersion": unit_rules.VERSION}


def page(task, q="", state="pending", page=1, page_size=20):
    if not task.get("unit_analysis"):
        raise ValueError("请先分析单元")
    groups = [effective(task, g) for g in task["unit_analysis"]["groups"].values()]
    if state != "all":
        groups = [g for g in groups if (g["status"] in {"pending", "unmatched"} if state == "pending" else g["status"] == state)]
    if q:
        query = q.casefold()
        groups = [g for g in groups if query in (g["rawCommunity"] + g["estate"] + g["building"] + g["rawUnit"]).casefold()]
    items = []
    for g in groups[(page - 1) * page_size:page * page_size]:
        items.append({k: v for k, v in g.items() if k not in {"rows", "sourceRows", "identity"}} |
                     {"rowCount": len(g["rows"]), "sourceUnits": g["sourceUnits"][:50]})
    return {"items": items, "total": len(groups), "page": page, "pageSize": page_size, "summary": summary(task), "revision": task.get("unit_review_revision", 0)}


def detail(task, key):
    group = task.get("unit_analysis", {}).get("groups", {}).get(key)
    if not group:
        raise ValueError("单元审核项已失效，请重新加载")
    return effective(task, group)


def confirm(task, changes, actor, revision=None):
    if task.get("last_export"):
        raise ValueError("任务已导出，请新建批次")
    if len(changes)>50:
        raise ValueError("一次最多确认50个单元组")
    if revision is not None and revision != task.get("unit_review_revision", 0):
        saved=task.get("unit_confirmations", {})
        if not all(key in saved and all(saved[key].get(field, "")==unit_rules.text(change.get(field, "")) for field in ("mode", "value", "evidence")) for key,change in changes.items()):
            raise mapping_jobs.MappingJobError("单元审核已变化，请重新加载后核对，当前输入保留", 409)
    validated = {}
    for key, change in changes.items():
        group = detail(task, key)
        mode = change["mode"]
        value, evidence = unit_rules.text(change.get("value")), unit_rules.text(change.get("evidence"))
        if mode not in {"dictionary", "manual", "unmatched"}:
            raise ValueError("单元确认方式无效")
        if mode != "unmatched" and (not group["building"] or not group["estateId"]):
            raise ValueError("请先确认楼盘和栋座，不能仅确认单元")
        if mode == "dictionary":
            allowed = set(group["dictionaryUnits"])
            if any(unit_rules.compact(v) in unit_rules.ZERO_LABELS for v in allowed):
                allowed.add("0单元")
            if not value or value not in allowed:
                raise ValueError("单元字典候选无效")
            if unit_rules.compact(value) in unit_rules.ZERO_LABELS:
                value = "0单元"
        if mode != "unmatched" and unit_rules.identity(value)=="0":
            value="0单元"
            if task.get("memory_scoped") and unit_rules.identity(group["rawUnit"])=="1" and (mode!="manual" or not evidence):
                raise ValueError("拆分来源的1转0须人工核实完整来源，并填写核实依据")
            if unit_rules.identity(group["rawUnit"])=="1" and not (unit_rules.dictionary_profile(tuple(group["dictionaryUnits"]))["zeroOnly"] and group["sourceUnits"]==["1"] and group["unknownCount"]==0):
                raise ValueError("1单元转0单元须字典明确无单元且整批该栋只有一个已知单元")
        if mode == "manual" and (not value or not evidence):
            raise ValueError("人工核实须填写最终单元和核实依据")
        if len(value) > 100 or len(evidence) > 500 or any(ord(c) < 32 for c in value + evidence):
            raise ValueError("单元和依据须为限定长度的单行文字")
        if mode == "unmatched":
            value = group["normalized"]
        validated[key] = {"mode": mode, "value": value, "evidence": evidence, "confirmed": True,
                          "actor": actor, "confirmedAt": core.utc_now_iso()}
    saved = task.setdefault("unit_confirmations", {})
    changed=False
    for key, value in validated.items():
        old = saved.get(key, {})
        # Retries with identical decisions preserve the original confirmation timestamp.
        if any(old.get(k) != value[k] for k in ("mode", "value", "evidence")):
            if old.get("memoryId"):
                task.get("memory_usage",{}).pop(old["memoryId"],None)
            saved[key] = value
            changed=True
    if changed:
        from .role_service import invalidate_review
        invalidate_review(task)
        task["unit_review_revision"] = task.get("unit_review_revision", 0) + 1


def start(task):
    with mapping_jobs.lock:
        if task.get("unit_analysis"):
            return {"state": "complete", "summary": summary(task)}
        if task.get("_unit_running"):
            return status(task)
        mapping_jobs.assert_idle(task)
        mapping_jobs._assert_input_available(task)
        if not enabled(task):
            raise ValueError("当前批次使用原单元规则，请新建出售批次")
        if not slots.acquire(blocking=False):
            raise mapping_jobs.MappingJobError("单元分析队列已满，请稍后重试", 429)
        task["_unit_running"] = True
        task["unit_job"] = {"state": "queued", "stage": "等待单元分析", "completed": 0, "total": len(task.get("rows", []))}
        try:
            executor.submit(_run, task)
        except Exception:
            task["_unit_running"] = False
            task["unit_job"].update(state="failed", stage="单元分析提交失败")
            slots.release()
            raise
        return status(task)


def _run(task):
    def progress(stage, completed, total):
        with lock:
            task["unit_job"].update(state="processing", stage=stage, completed=completed, total=total)
    try:
        analyze(task, progress)
        with mapping_jobs.lock, lock:
            task["_unit_running"] = False
            task["unit_job"].update(state="complete", stage="单元分析完成", completed=len(task["rows"]))
    except Exception as exc:
        with lock:
            task["unit_job"].update(state="failed", stage="单元分析失败", error=str(exc))
    finally:
        with mapping_jobs.lock:
            task["_unit_running"] = False
        slots.release()


def status(task):
    with lock:
        result = dict(task.get("unit_job", {"state": "complete" if task.get("unit_analysis") else "idle", "stage": "请分析单元"}))
        if result["state"] == "complete":
            result["summary"] = summary(task)
        return result


def row_result(task, row_number):
    analysis = analyze(task)
    return effective(task, analysis["groups"][analysis["rowKeys"][row_number]])


def snapshot(task):
    return {"version": task.get("unit_rules_version"), "sourceCountBasis": "whole-source-batch",
            "summary": summary(task), "confirmations": task.get("unit_confirmations", {})}


def refresh_dictionary(task):
    """Explicitly adopt a newer dictionary and recheck all dependent identities."""
    from .dictionary_service import dictionary_snapshot
    with mapping_jobs.input_change(task):
        if not enabled(task) or not task.get("managed_dictionary"):
            raise ValueError("当前批次不支持更新字典，请新建出售批次")
        if task.get("last_export"):
            raise ValueError("任务已导出，请新建批次")
        latest = dictionary_snapshot()
    with mapping_jobs.lock:
        mapping_jobs.assert_idle(task)
        mapping_jobs._assert_input_available(task)
        if task.get("last_export"):
            raise ValueError("任务已导出，请新建批次")
        if latest["version"] == task.get("dictionary_version", task.get("_dictionary_snapshot", {}).get("version")):
            return {"changed": False}
        previous = dict(task)
        mapping = copy.deepcopy(task["mapping"])
        try:
            task.update(_dictionary_snapshot=latest, dictionary_version=latest["version"])
            task.pop("estate_review_groups", None)  # bypass the unchanged-mapping cache
            mapping_jobs.submit(task, mapping)
            task["unit_review_revision"] = previous.get("unit_review_revision", 0) + 1
        except Exception:
            task.clear()
            task.update(previous)
            raise
        return {"changed": True}
