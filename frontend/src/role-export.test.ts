import { expect, test } from "bun:test";
import { exportByRoleMode, stepAfterCleaning } from "./role-export";
import type { ExportResponse } from "./api";

const output = { downloadUrl: "/api/reports/1/download" } as ExportResponse;

for (const cleanOnly of [false, true]) {
  test(`skip exports the cleaning result without consulting a roster (${cleanOnly})`, async () => {
    const calls: unknown[] = [];
    const result = await exportByRoleMode("current-batch", cleanOnly, "original", {
      baseline: async (...args) => { calls.push(args); return output; },
      roles: async () => { throw new Error("missing roster or unresolved personnel must not block skip"); },
      completed: async () => { throw new Error("must not enrich roles"); },
    }, () => { throw new Error("no role export key needed"); });
    expect(result).toBe(output);
    expect(calls).toEqual([["current-batch", cleanOnly]]);
  });
}

test("chosen completion exports the current analysis and keeps the retry key", async () => {
  const calls: unknown[] = [];
  await exportByRoleMode("batch", false, "complete", {
    baseline: async () => { throw new Error("must not silently skip"); },
    roles: async () => ({ analysisVersion: 8, counts: { unassignedNames: 0 } }),
    completed: async (...args) => { calls.push(args); return output; },
  }, () => "same-export-request");
  expect(calls).toEqual([["batch", { analysisVersion: 8, cleanOnly: false, requestKey: "same-export-request" }]]);
});

test("unassigned people block completion but the same batch can switch to original export", async () => {
  let enriched = 0;
  const services = {
    baseline: async () => output,
    roles: async () => ({ analysisVersion: 1, counts: { unassignedNames: 73 } }),
    completed: async () => { enriched++; return output; },
  };
  await expect(exportByRoleMode("batch", false, "complete", services, () => "key")).rejects.toThrow("直接导出");
  expect(await exportByRoleMode("batch", false, "original", services, () => "key")).toBe(output);
  expect(enriched).toBe(0);
});

test("completed unit analysis waits for a choice and restores the chosen path", () => {
  expect(stepAfterCleaning(false, null)).toBe(9);
  expect(stepAfterCleaning(false, "original")).toBe(7);
  expect(stepAfterCleaning(false, "complete")).toBe(8);
  expect(stepAfterCleaning(true, null)).toBe(7);
});

test("a failed baseline export stays a failure instead of falling back to role matching", async () => {
  await expect(exportByRoleMode("batch", false, "original", {
    baseline: async () => { throw new Error("connection lost"); },
    roles: async () => { throw new Error("must not analyze"); },
    completed: async () => output,
  }, () => "key")).rejects.toThrow("connection lost");
});
