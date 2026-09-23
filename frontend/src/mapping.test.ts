/// <reference types="bun" />
import { afterEach, expect, test } from "bun:test";
import { checkMapping, mappingStatus, recoverMappingStatus, waitForMapping } from "./mapping";

const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });
const result = { reviews: [], errors: [], autoCount: 12 };
const complete = { state: "complete" as const, stage: "楼盘检查完成", result, mapping: {} };

test("lost submission response recovers by GET without a second POST", async () => {
  const methods: string[] = [];
  globalThis.fetch = (async (_url: unknown, options: RequestInit) => {
    methods.push(options.method || "GET");
    if (options.method === "POST") throw new TypeError("NetworkError when attempting to fetch resource.");
    return Response.json({ ...complete, mapping: { 楼盘: "小区" } });
  }) as typeof fetch;
  expect(await checkMapping("task", { 楼盘: "小区" }, () => {}, new AbortController().signal)).toEqual(result);
  expect(methods).toEqual(["POST", "GET"]);
});

test("polling retries a dropped connection and reports progress", async () => {
  let calls = 0;
  const stages: string[] = [];
  globalThis.fetch = (async () => {
    if (++calls === 1) throw new TypeError("NetworkError");
    return Response.json(complete);
  }) as unknown as typeof fetch;
  expect(await waitForMapping("task", { state: "processing", stage: "正在检查楼盘", completed: 2, total: 10 },
    (stage) => stages.push(stage), new AbortController().signal)).toEqual(result);
  expect(stages).toContain("正在检查楼盘（2/10）");
  expect(stages.some((stage) => stage.includes("重新获取"))).toBe(true);
  expect(calls).toBe(2);
});

test("a non-JSON gateway failure is recovered by querying the same job", async () => {
  let calls = 0;
  globalThis.fetch = (async () => ++calls === 1 ? new Response("Bad Gateway", { status: 502 }) : Response.json(complete)) as unknown as typeof fetch;
  expect(await checkMapping("task", {}, () => {}, new AbortController().signal)).toEqual(result);
  expect(calls).toBe(2);
});

test("connection loss while reading accepted response body still recovers the job", async () => {
  const methods: string[] = [];
  globalThis.fetch = (async (_url: unknown, options: RequestInit) => {
    methods.push(options.method || "GET");
    if (methods.length === 1) return { ok: true, json: async () => { throw new TypeError("NetworkError"); } } as unknown as Response;
    return Response.json(complete);
  }) as typeof fetch;
  expect(await checkMapping("task", {}, () => {}, new AbortController().signal)).toEqual(result);
  expect(methods).toEqual(["POST", "GET"]);
});

test("conflicting mapping is reported without polling or resubmitting", async () => {
  let calls = 0;
  globalThis.fetch = (async () => { calls++; return Response.json({ error: "请等待当前楼盘检查完成" }, { status: 409 }); }) as unknown as typeof fetch;
  await expect(checkMapping("task", {}, () => {}, new AbortController().signal)).rejects.toThrow("等待");
  expect(calls).toBe(1);
});

test("a lost changed-mapping submission cannot reuse the previous completed result", async () => {
  globalThis.fetch = (async (_url: unknown, options: RequestInit) => {
    if (options.method === "POST") throw new TypeError("NetworkError");
    return Response.json({ ...complete, mapping: { 楼盘: "小区", 栋座: "__ignore__" } });
  }) as typeof fetch;
  await expect(checkMapping("task", { 楼盘: "小区", 栋座: "栋幢" }, () => {}, new AbortController().signal)).rejects.toThrow("尚未提交成功");
});

test("worker failure and missing results cannot advance to review", async () => {
  await expect(waitForMapping("task", { state: "failed", stage: "失败", error: "检查失败" }, () => {}, new AbortController().signal)).rejects.toThrow("检查失败");
  await expect(waitForMapping("task", { state: "complete", stage: "完成" }, () => {}, new AbortController().signal)).rejects.toThrow("结果缺失");
});

test("refresh requests recovery context with GET only", async () => {
  let url = "";
  let method = "";
  globalThis.fetch = (async (input: unknown, options: RequestInit) => {
    url = String(input); method = options.method || "GET"; return Response.json(complete);
  }) as typeof fetch;
  expect(await mappingStatus("task", new AbortController().signal, true)).toEqual(complete);
  expect(url).toBe("/api/tasks/task/mapping?restore=true");
  expect(method).toBe("GET");
});

test("refresh recovery retries a temporary disconnect", async () => {
  let calls = 0;
  globalThis.fetch = (async () => {
    if (++calls === 1) throw new TypeError("NetworkError");
    return Response.json(complete);
  }) as unknown as typeof fetch;
  expect(await recoverMappingStatus("task", () => {}, new AbortController().signal)).toEqual(complete);
  expect(calls).toBe(2);
});

test("leaving the page stops polling without cancelling the server job", async () => {
  const controller = new AbortController();
  let calls = 0;
  globalThis.fetch = (async () => { calls++; return Response.json(complete); }) as unknown as typeof fetch;
  controller.abort();
  await expect(checkMapping("task", {}, () => {}, controller.signal)).rejects.toThrow();
  expect(calls).toBe(0);
});
