import { afterEach, expect, test } from "bun:test";
import { connectionError, fetchJsonWithProgress } from "./response";

const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });

function streamed(chunks: Uint8Array[], gapMs: number, stall = false) {
  globalThis.fetch = (async (_url: unknown, options: RequestInit) => new Response(new ReadableStream({
    start(controller) {
      let index = 0;
      const timer = setInterval(() => {
        if (index < chunks.length) controller.enqueue(chunks[index++]);
        else if (!stall) { clearInterval(timer); controller.close(); }
      }, gapMs);
      options.signal?.addEventListener("abort", () => {
        clearInterval(timer);
        controller.error(new DOMException("Aborted", "AbortError"));
      }, { once: true });
    },
  }))) as unknown as typeof fetch;
}

test("a progressing download can exceed the idle timeout and preserve split UTF-8", async () => {
  const input = { name: "楼盘检查结果", rows: 66189 };
  const bytes = new TextEncoder().encode(JSON.stringify(input));
  const chunks = Array.from({ length: Math.ceil(bytes.length / 4) }, (_, i) => bytes.slice(i * 4, i * 4 + 4));
  streamed(chunks, 10);
  const progress: number[] = [];
  const started = Date.now();
  const { data } = await fetchJsonWithProgress("/result", {}, (size) => progress.push(size), 50);
  expect(Date.now() - started).toBeGreaterThan(50);
  expect(data).toEqual(input);
  expect(progress.at(-1)).toBe(bytes.length);
});

test("a stalled body still times out instead of waiting indefinitely", async () => {
  streamed([new TextEncoder().encode('{"result":')], 5, true);
  await expect(fetchJsonWithProgress("/result", {}, undefined, 25)).rejects.toThrow("Aborted");
});

test("leaving the page aborts a receiving body", async () => {
  streamed([new TextEncoder().encode('{"result":')], 5, true);
  const controller = new AbortController();
  const response = fetchJsonWithProgress("/result", { signal: controller.signal });
  setTimeout(() => controller.abort(), 15);
  await expect(response).rejects.toThrow("Aborted");
});

test("reads a 7.8 MB result without truncating it", async () => {
  const input = { value: "x".repeat(7_800_000) };
  const body = new TextEncoder().encode(JSON.stringify(input));
  globalThis.fetch = (async () => new Response(new ReadableStream({
    start(controller) {
      for (let i = 0; i < body.length; i += 64 * 1024) controller.enqueue(body.slice(i, i + 64 * 1024));
      controller.close();
    },
  }))) as unknown as typeof fetch;
  expect((await fetchJsonWithProgress("/result")).data.value.length).toBe(7_800_000);
});

test("a gateway HTML error keeps its HTTP status", async () => {
  globalThis.fetch = (async () => new Response("Bad Gateway", { status: 502 })) as unknown as typeof fetch;
  const result = await fetchJsonWithProgress("/result");
  expect(result.response.status).toBe(502);
  expect(result.data).toEqual({});
});

test("network messages preserve selections and do not suggest another upload", () => {
  expect(connectionError(new TypeError("NetworkError when attempting to fetch resource."))).toContain("无需重新上传");
  expect(connectionError(new Error("Invalid selection"))).toBeUndefined();
});
