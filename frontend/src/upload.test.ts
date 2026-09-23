/// <reference types="bun" />
import { afterEach, expect, test } from "bun:test";
import { pollUpload, uploadFile } from "./upload";

const originalXHR = globalThis.XMLHttpRequest;
const originalFetch = globalThis.fetch;
const originalNow = Date.now;
afterEach(() => { globalThis.XMLHttpRequest = originalXHR; globalThis.fetch = originalFetch; Date.now = originalNow; });
const result = { sheets: [], received: { name: "test.xlsx", size: 4, sizeMB: 0 } };
const complete = { state: "complete", stage: "完成", result };

function mockReceive(status = 202, text = "", event: "load" | "error" | "timeout" = "load") {
  const headers: Record<string, string> = {};
  let sent: Blob | null = null;
  let transmissions = 0;
  class FakeXHR {
    status = status; responseText = text; timeout = 0;
    upload: Record<string, Function> = {}; onload?: Function; onerror?: Function; onabort?: Function; ontimeout?: Function;
    open() {}
    setRequestHeader(key: string, value: string) { headers[key] = value; }
    send(body: Blob) { sent = body; transmissions++; queueMicrotask(() => this[`on${event}`]?.()); }
    abort() { this.onabort?.(); }
  }
  globalThis.XMLHttpRequest = FakeXHR as unknown as typeof XMLHttpRequest;
  return { headers, body: () => sent, transmissions: () => transmissions };
}

test("binary upload requests async receipt and resolves polled result", async () => {
  const transport = mockReceive();
  globalThis.fetch = (async () => Response.json(complete)) as unknown as typeof fetch;
  const stages: string[] = [];
  expect(await uploadFile("task", new File([new Uint8Array([80, 75, 3, 4])], "test.xlsx"), (stage) => stages.push(stage), new AbortController().signal)).toEqual(result);
  expect(transport.headers.Prefer).toBe("respond-async");
  expect(transport.headers["X-Task-Id"]).toBe("task");
  expect(new Uint8Array(await transport.body()!.arrayBuffer())).toEqual(new Uint8Array([80, 75, 3, 4]));
  expect(stages).toContain("完成");
});

for (const receipt of ["network", "timeout", "gateway"] as const) {
  test(`${receipt} loses upload receipt but queries the existing task without retransmitting`, async () => {
    const transport = receipt === "gateway" ? mockReceive(502, "<html>Bad Gateway</html>") : mockReceive(0, "", receipt === "network" ? "error" : "timeout");
    const queries: string[] = [];
    globalThis.fetch = (async (url: unknown, options: RequestInit) => {
      queries.push(String(url));
      expect(options.method || "GET").toBe("GET");
      return Response.json(complete);
    }) as typeof fetch;
    expect(await uploadFile("task", new File(["x"], "test.xlsx"), () => {}, new AbortController().signal)).toEqual(result);
    expect(queries).toEqual(["/api/tasks/task/upload"]);
    expect(transport.transmissions()).toBe(1);
  });
}

for (const status of [401, 413, 429]) {
  test(`explicit HTTP ${status} refusal is not replaced with a previous upload result`, async () => {
    mockReceive(status, JSON.stringify({ error: "明确拒绝" }));
    let calls = 0;
    globalThis.fetch = (async () => { calls++; return Response.json(complete); }) as unknown as typeof fetch;
    await expect(uploadFile("task", new File(["x"], "test.xlsx"), () => {}, new AbortController().signal)).rejects.toThrow("明确拒绝");
    expect(calls).toBe(0);
  });
}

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

test("refresh can restore upload results using only the task id and expected filename", async () => {
  const transport = mockReceive();
  globalThis.fetch = (async (url: unknown, options: RequestInit) => {
    expect(String(url)).toBe("/api/tasks/task%2Fid/upload");
    expect(options.credentials).toBe("same-origin");
    expect(options.method || "GET").toBe("GET");
    return Response.json(complete);
  }) as typeof fetch;
  expect(await pollUpload("task/id", () => {}, new AbortController().signal, "test.xlsx")).toEqual(result);
  expect(transport.transmissions()).toBe(0);
});

test("accepted upload recovers fetch, gateway and response-body connection losses without retransmitting", async () => {
  const transport = mockReceive();
  let calls = 0;
  const stages: string[] = [];
  globalThis.fetch = (async () => {
    calls++;
    if (calls === 1) throw new TypeError("NetworkError");
    if (calls === 2) return new Response("Bad Gateway", { status: 502 });
    if (calls === 3) {
      const response = Response.json(complete);
      response.json = async () => { throw new TypeError("NetworkError while reading body"); };
      return response;
    }
    return Response.json(complete);
  }) as unknown as typeof fetch;
  expect(await uploadFile("task", new File(["x"], "test.xlsx"), (stage) => stages.push(stage), new AbortController().signal)).toEqual(result);
  expect(calls).toBe(4);
  expect(transport.transmissions()).toBe(1);
  expect(stages.filter((stage) => stage.includes("恢复上传进度"))).toHaveLength(3);
}, 10_000);

test("five consecutive disconnections ask to recover progress instead of uploading again", async () => {
  let calls = 0;
  globalThis.fetch = (async () => { calls++; throw new TypeError("NetworkError"); }) as unknown as typeof fetch;
  let failure = "";
  try { await pollUpload("task", () => {}, new AbortController().signal, "test.xlsx"); }
  catch (error) { failure = (error as Error).message; }
  expect(calls).toBe(5);
  expect(failure).toContain("恢复上传进度");
  expect(failure).toContain("已有任务");
  expect(failure).not.toContain("重新创建");
  expect(failure).not.toContain("重新上传");
}, 10_000);

test("receiving and storage stages remain pending until the result arrives", async () => {
  const states = [
    { state: "receiving", stage: "正在接收文件" },
    { state: "processing", stage: "正在保存原始文件" },
    complete,
  ];
  const stages: string[] = [];
  globalThis.fetch = (async () => Response.json(states.shift())) as unknown as typeof fetch;
  expect(await pollUpload("task", (stage) => stages.push(stage), new AbortController().signal, "test.xlsx")).toEqual(result);
  expect(stages).toEqual(["正在接收文件", "正在保存原始文件", "完成"]);
});

test("lost receipt cannot accept an older result for a different filename", async () => {
  mockReceive(0, "", "error");
  globalThis.fetch = (async () => Response.json(complete)) as unknown as typeof fetch;
  await expect(uploadFile("task", new File(["x"], "new.xlsx"), () => {}, new AbortController().signal)).rejects.toThrow("文件不一致");
});

test("idle explicitly reports that the server has not received a file", async () => {
  globalThis.fetch = (async () => Response.json({ state: "idle", stage: "请选择文件" })) as unknown as typeof fetch;
  await expect(pollUpload("task", () => {}, new AbortController().signal)).rejects.toThrow("尚未接收文件");
});

test("status authentication refusal fails immediately without network retries", async () => {
  let calls = 0;
  globalThis.fetch = (async () => { calls++; return new Response("Unauthorized", { status: 401 }); }) as unknown as typeof fetch;
  await expect(pollUpload("task", () => {}, new AbortController().signal)).rejects.toThrow("登录已失效");
  expect(calls).toBe(1);
});

test("ten-minute polling limit preserves the option to query the existing task", async () => {
  let now = 0;
  Date.now = () => now;
  let calls = 0;
  globalThis.fetch = (async () => {
    calls++; now += 10 * 60 * 1000;
    return Response.json({ state: "processing", stage: "正在保存原始文件" });
  }) as unknown as typeof fetch;
  await expect(pollUpload("task", () => {}, new AbortController().signal)).rejects.toThrow("恢复上传进度”继续查询已有任务");
  expect(calls).toBe(1);
});

test("100 MiB size limit rejects before transmitting or polling", async () => {
  const transport = mockReceive();
  let calls = 0;
  globalThis.fetch = (async () => { calls++; return Response.json(complete); }) as unknown as typeof fetch;
  const file = new File(["x"], "too-large.xlsx");
  Object.defineProperty(file, "size", { value: 100 * 1024 * 1024 + 1 });
  await expect(uploadFile("task", file, () => {}, new AbortController().signal)).rejects.toThrow("超过 100 MiB");
  expect(calls).toBe(0);
  expect(transport.transmissions()).toBe(0);
});
