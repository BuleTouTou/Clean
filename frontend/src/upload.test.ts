/// <reference types="bun" />
import { afterEach, expect, test } from "bun:test";
import { uploadFile } from "./upload";

const originalXHR = globalThis.XMLHttpRequest;
const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.XMLHttpRequest = originalXHR; globalThis.fetch = originalFetch; });

function mockReceive(status = 202, text = "") {
  const headers: Record<string, string> = {};
  let sent: Blob | null = null;
  class FakeXHR {
    status = status; responseText = text; timeout = 0;
    upload: Record<string, Function> = {}; onload?: Function; onerror?: Function; onabort?: Function;
    open() {}
    setRequestHeader(key: string, value: string) { headers[key] = value; }
    send(body: Blob) { sent = body; queueMicrotask(() => this.onload?.()); }
    abort() { this.onabort?.(); }
  }
  globalThis.XMLHttpRequest = FakeXHR as unknown as typeof XMLHttpRequest;
  return { headers, body: () => sent };
}

test("binary upload requests async receipt and resolves polled result", async () => {
  const transport = mockReceive();
  const result = { sheets: [], received: { name: "test.xlsx", size: 4, sizeMB: 0 } };
  globalThis.fetch = (async () => Response.json({ state: "complete", stage: "完成", result })) as unknown as typeof fetch;
  const stages: string[] = [];
  expect(await uploadFile("task", new File([new Uint8Array([80, 75, 3, 4])], "test.xlsx"), (stage) => stages.push(stage), new AbortController().signal)).toEqual(result);
  expect(transport.headers.Prefer).toBe("respond-async");
  expect(transport.headers["X-Task-Id"]).toBe("task");
  expect(new Uint8Array(await transport.body()!.arrayBuffer())).toEqual(new Uint8Array([80, 75, 3, 4]));
  expect(stages).toContain("完成");
});

test("non-JSON gateway error is actionable", async () => {
  mockReceive(502, "<html>Bad Gateway</html>");
  await expect(uploadFile("task", new File(["x"], "test.xlsx"), () => {}, new AbortController().signal)).rejects.toThrow("502");
});

test("background failure is not reported as success", async () => {
  mockReceive();
  globalThis.fetch = (async () => Response.json({ state: "failed", error: "识别失败，请重试" })) as unknown as typeof fetch;
  await expect(uploadFile("task", new File(["x"], "test.xlsx"), () => {}, new AbortController().signal)).rejects.toThrow("识别失败");
});

test("aborted upload stops before transmission", async () => {
  const transport = mockReceive();
  const controller = new AbortController(); controller.abort();
  await expect(uploadFile("task", new File(["x"], "test.xlsx"), () => {}, controller.signal)).rejects.toThrow("已取消");
  expect(transport.body()).toBeNull();
});
