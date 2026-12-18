"""Unit identity and import formatting, independent of workbook columns or I/O."""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

VERSION = "1.0"
ZERO_LABELS = {"无单元", "0单元", "零单元", "0"}
RECOMPUTED_ISSUES = {"楼盘无法确认", "栋座无法确认", "栋座存在多个冲突候选", "栋座字典未覆盖",
    "单元无法确认", "单元未核验", "单元为空，待核对", "单元存在多个冲突候选",
    "栋座字典未覆盖，单元未核验", "完全缺失总价(万)", "完全缺失月租金"}
CN_DIGITS = dict(zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))


def text(value):
    return str("" if value is None else value).strip()


def compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text(value)))


def chinese_number(value):
    """Parse digit strings and positional Chinese numbers; never concatenate 十."""
    if re.fullmatch(r"\d+", value):
        return int(value)
    if not value or not re.fullmatch(r"[零〇一二两三四五六七八九十百千]+", value):
        return None
    if not re.search(r"[十百千]", value):
        return int("".join(str(CN_DIGITS[c]) for c in value))
    total, digit, last_place = 0, 0, 10000
    for char in value:
        if char in CN_DIGITS:
            digit = CN_DIGITS[char]
        else:
            place = {"十": 10, "百": 100, "千": 1000}[char]
            if place >= last_place:
                return None
            total += (digit or 1) * place
            digit, last_place = 0, place
    return total + digit


@lru_cache(maxsize=8192)
def identity(value):
    s = compact(value)
    if not s:
        return ""
    if s in ZERO_LABELS:
        return "0"
    base = re.sub(r"(?:单元|楼|座)$", "", s)
    number = chinese_number(base)
    if number is not None:
        return str(number)
    return base.upper() if re.fullmatch(r"(?:[A-Za-z]+[0-9]*|[甲乙丙丁东西南北中]+)", base) else ""


def formatted(value):
    s = compact(value)
    if not s:
        return ""
    token = identity(s)
    if token == "0":
        return "0单元"
    if s.endswith(("单元", "楼", "座")):
        return s
    return s + "单元" if token else text(value)


@lru_cache(maxsize=4096)
def dictionary_profile(values):
    """Explicitly empty/unknown labels must not become 'no units'."""
    matches = {}
    zero, unknown = False, False
    for value in values:
        s = compact(value)
        if s in ZERO_LABELS:
            zero = True
            continue
        token = identity(s)
        if not token:
            unknown = True
        else:
            matches.setdefault(token, set()).add(text(value))
    return {"zero": zero, "zeroOnly": zero and not matches and not unknown,
            "matches": {k: sorted(v) for k, v in matches.items()}, "unknown": unknown}


def decide(raw, dictionary_units, source_units, unknown_count=0, building_covered=True):
    """Format without guessing; 1→0 requires one known unit in the whole batch."""
    raw = text(raw)
    normalized = formatted(raw)
    values = tuple(sorted({text(v) for v in dictionary_units}))
    profile = dictionary_profile(values)
    result = {"rawUnit": raw, "normalized": normalized, "suggested": normalized,
              "final": normalized, "formatStatus": "normalized" if raw != normalized else "unchanged",
              "coverage": "uncovered", "status": "pending", "rule": "unit-unverified",
              "basis": "单元未在字典内核实", "candidates": [], "issues": ["单元未核验"]}
    if not building_covered:
        result.update(rule="building-uncovered", basis="栋座未被字典覆盖，单元仅规范写法",
                      issues=["栋座字典未覆盖，单元未核验"])
        return result
    if not raw:
        result.update(rule="unit-empty", basis="源单元为空，不能自动补值", issues=["单元为空，待核对"])
        return result
    token = identity(raw)
    if token == "0" and profile["zero"]:
        result.update(final="0单元", suggested="0单元", coverage="covered", status="auto",
                      rule="no-unit-zero", basis="字典明确标注无单元，导入使用0单元", issues=[])
        return result
    if token == "1" and profile["zeroOnly"] and set(source_units) == {"1"} and unknown_count == 0:
        result.update(final="0单元", suggested="0单元", coverage="covered", status="auto",
                      rule="single-source-unit-zero", issues=[],
                      basis="字典明确为无单元；整批源数据该栋仅有1单元且无未知单元，导入改为0单元")
        return result
    matches = profile["matches"].get(token, []) if token else []
    # An exact dictionary spelling can disambiguate synonymous-looking labels.
    exact = [v for v in matches if compact(v) == compact(raw)]
    candidates = exact or matches
    result["candidates"] = candidates
    if len(candidates) == 1:
        result.update(final=candidates[0], suggested=candidates[0], coverage="covered", status="auto",
                      rule="unique-unit-identity", basis="完整单元标识唯一对应字典，保留原单元编号", issues=[])
    elif len(candidates) > 1:
        result.update(final=raw, suggested=raw, rule="unit-conflict", basis="单元标识对应多个字典候选，需人工选择",
                      issues=["单元存在多个冲突候选"])
    elif profile["zeroOnly"] and token == "1":
        result.update(basis="字典为无单元，但整批源数据该栋存在多个或未知单元，不能自动将1改0")
    elif not values or profile["unknown"]:
        result.update(basis="字典未提供明确单元资料，空白及其他标签不能当作无单元")
    return result


def building_identity(value):
    s = compact(value)
    if re.search(r"[、,/，;；]|\d\s*[-~至]\s*\d", s):
        return ""
    s = re.sub(r"[（）()]", "", s)
    s = re.sub(r"(?:号楼|号栋|号幢|号座|栋|幢|楼|座|#)$", "", s)
    s = re.sub(r"[零〇一二两三四五六七八九十百千]+", lambda m: str(chinese_number(m[0])), s)
    s = re.sub(r"\d+", lambda m: str(int(m[0])), s)
    return s.upper()


def matching_buildings(raw, buildings, phase=""):
    """Match complete identities within the caller's confirmed estate/phase scope."""
    token = building_identity(raw)
    if not token:
        return []
    phase_token = building_identity(phase)
    # A bare building identifier may omit the already confirmed phase prefix.
    # Keep explicit source prefixes intact, and never concatenate numeric phases
    # with numeric building IDs (phase 2 + building 1 must not become building 21).
    bare = bool(re.fullmatch(r"(?:\d+[A-Z]?|[A-Z]+\d*|[甲乙丙丁]+)", token))
    prefixed = phase_token + token if bare and re.search(r"(?:期|区|里|号院)$", phase_token) else ""
    return [b for b in buildings if token == building_identity(b)
            or (phase_token and token == phase_token + building_identity(b))
            or (prefixed and prefixed == building_identity(b))]


def phase_numbers(value):
    """Normalize complete Chinese numbers only at explicit phase/courtyard suffixes."""
    return re.sub(r"[零〇一二两三四五六七八九十百千]+(?=期|区|号院)",
                  lambda m: str(chinese_number(m[0])) if chinese_number(m[0]) is not None else m[0], text(value))


def retained_source_issues(value):
    """Keep unrelated source issues; only this workflow's known issues are rebuilt."""
    retained = []
    for segment in re.split(r"[；;\n]+", text(value)):
        segment = segment.strip()
        if not segment or segment in RECOMPUTED_ISSUES:
            continue
        retained.extend(part.strip() for part in re.split(r"[，,]", segment)
                        if part.strip() and part.strip() not in RECOMPUTED_ISSUES)
    return retained
