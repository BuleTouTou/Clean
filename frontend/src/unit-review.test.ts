import { expect, test } from "bun:test";
import type { UnitReviewItem } from "./api";
import { batchCandidates, dictionaryOptions, validateConfirmation } from "./unit-review";

function item(patch: Partial<UnitReviewItem> = {}): UnitReviewItem {
  return { key: "a", rawCommunity: "样例", rawBuilding: "1", building: "1号楼", estate: "样例一期", phase: "一期", estateId: "estate-a",
    rawUnit: "1", normalized: "1单元", suggested: "0单元", final: "0单元", coverage: "covered", status: "auto",
    formatStatus: "normalized", rule: "single-source-unit-zero", basis: "整批一个单元", candidates: [], dictionaryUnits: ["无单元"],
    sourceUnits: ["1"], sourceUnitCount: 1, unknownCount: 0, rowCount: 2, buildingIssues: [], issues: [], confirmed: false, mode: "", evidence: "", ...patch };
}

test("no-unit dictionary option exports literal zero and keeps unknown blank out", () => {
  expect(dictionaryOptions(item({ dictionaryUnits: ["无单元", "0", "", "1单元"] }))).toEqual(["0单元", "1单元"]);
});

test("manual text alone cannot verify and unidentified buildings cannot pass", () => {
  expect(validateConfirmation(item(), { mode: "manual", value: "7单元" })).toContain("依据");
  expect(validateConfirmation(item({ building: "" }), { mode: "dictionary", value: "0单元" })).toContain("栋座");
  expect(validateConfirmation(item(), { mode: "dictionary", value: "10单元" })).toContain("有效");
  expect(validateConfirmation(item(), { mode: "manual", value: "7单元", evidence: "实地核对" })).toBeNull();
});

test("batch only covers identical proven rules and excludes unknown multi-unit or conflicting groups", () => {
  const seed = item();
  const eligible = item({ key: "b", rowCount: 50 });
  const pending = item({ key: "c", status: "pending", coverage: "uncovered", final: "1单元", sourceUnitCount: 2 });
  const different = item({ key: "d", rule: "no-unit-zero" });
  const conflict = item({ key: "e", buildingIssues: ["栋座冲突"] });
  expect(batchCandidates([seed, eligible, pending, different, conflict], seed).map(i => i.key)).toEqual(["a", "b"]);
});

import { automaticUnitAnalysis } from "./unit-analysis";
import type { UnitJobStatus, UnitSummary } from "./generated/components";
const automaticSummary: UnitSummary = { auto: 2, manual: 0, unverified: 1, totalRows: 3, totalGroups: 3,
  dictionaryVersion: {}, ruleVersion: "1.0" };
const noWait = async () => {};

test("automatic flow completes with unresolved exceptions and no confirmation request", async () => {
  let starts = 0;
  const states: UnitJobStatus[] = [{ state: "idle" }, { state: "processing" }, { state: "complete", summary: automaticSummary }];
  const seen: string[] = [];
  const result = await automaticUnitAnalysis({ unitStatus: async () => states.shift()!,
    analyzeUnits: async () => { starts++; return { state: "queued" }; } }, "batch", job => seen.push(job.state), new AbortController().signal, noWait);
  expect(result.unverified).toBe(1);
  expect(result.manual).toBe(0);
  expect(starts).toBe(1);
  expect(seen).toEqual(["queued", "processing", "complete"]);
});

test("refresh resumes completed analysis without reapplying or confirming units", async () => {
  const result = await automaticUnitAnalysis({ unitStatus: async () => ({ state: "complete", summary: automaticSummary }),
    analyzeUnits: async () => { throw new Error("must not resubmit"); } }, "batch", () => {}, new AbortController().signal, noWait);
  expect(result).toEqual(automaticSummary);
});

test("lost submission response reads the same accepted job instead of starting again", async () => {
  let starts = 0;
  const states: UnitJobStatus[] = [{ state: "idle" }, { state: "complete", summary: automaticSummary }];
  const result = await automaticUnitAnalysis({ unitStatus: async () => states.shift()!,
    analyzeUnits: async () => { starts++; throw new Error("connection lost"); } }, "batch", () => {}, new AbortController().signal, noWait);
  expect(result).toEqual(automaticSummary);
  expect(starts).toBe(1);
});

test("failed or missing analysis cannot advance to export", async () => {
  for (const final of [{ state: "failed", error: "分析失败" }, { state: "complete" }] as UnitJobStatus[]) {
    const states: UnitJobStatus[] = [{ state: "processing" }, final];
    await expect(automaticUnitAnalysis({ unitStatus: async () => states.shift()!, analyzeUnits: async () => { throw new Error("must not start"); } },
      "batch", () => {}, new AbortController().signal, noWait)).rejects.toThrow();
  }
});

test("leaving automatic analysis prevents completion without cancelling the job", async () => {
  const controller = new AbortController();
  let reads = 0;
  await expect(automaticUnitAnalysis({ unitStatus: async () => { reads++; return { state: "processing" }; },
    analyzeUnits: async () => { throw new Error("must not start"); } }, "batch", () => {}, controller.signal,
    async () => { controller.abort(); })).rejects.toThrow();
  expect(reads).toBe(1);
});
