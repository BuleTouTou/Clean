import type { UnitReviewItem, UnitConfirmation } from "./api";

export function dictionaryOptions(item: UnitReviewItem): string[] {
  return [...new Set(item.dictionaryUnits.map((value) => ["无单元", "0", "零单元", "0单元"].includes(value.trim()) ? "0单元" : value).filter(Boolean))];
}

export function validateConfirmation(item: UnitReviewItem, value: UnitConfirmation): string | null {
  if (value.mode === "unmatched") return null;
  if (!item.estateId || !item.building) return "请先确认楼盘和栋座";
  if (!value.value?.trim()) return "请填写最终单元";
  if (value.mode === "dictionary" && !dictionaryOptions(item).includes(value.value)) return "请选择有效字典单元";
  if (value.mode === "manual" && !value.evidence?.trim()) return "人工核实必须填写依据";
  return null;
}

export function batchCandidates(items: UnitReviewItem[], seed: UnitReviewItem): UnitReviewItem[] {
  // Batch only one explicit rule, preserving ambiguity and the whole-batch zero guard.
  return items.filter((item) => item.rule === seed.rule && item.status === "auto" && item.coverage === "covered"
    && !!item.building && !!item.estateId && !item.buildingIssues.length && dictionaryOptions(item).includes(item.final));
}
