import type { BatchKind, MappingResponse, SelectSheetResponse, SheetInfo } from "./api";

export interface MappingStatus {
  state: "idle" | "queued" | "processing" | "complete" | "failed";
  stage: string;
  completed?: number;
  total?: number;
  result?: MappingResponse;
  error?: string;
  mapping?: Record<string, string | string[]>;
  workflow?: {
    kind: BatchKind;
    entrustDate: string;
    originalName: string;
    sheets: SheetInfo[];
    sheet: string;
    headerRow: number;
    sheetResult: SelectSheetResponse | null;
    mapping: Record<string, string>;
    sourceAvailable: boolean;
  };
}

class StatusError extends Error {
  constructor(message: string, readonly retryable = false) { super(message); }
}

async function statusRequest(url: string, signal: AbortSignal, body?: unknown): Promise<MappingStatus> {
  signal.throwIfAborted();
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, 15_000);
  try {
    const response = await fetch(url, {
      method: body === undefined ? "GET" : "POST", credentials: "same-origin", signal: controller.signal,
      ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
    let data;
    try {
      data = await response.json();
    } catch (error) {
      // Losing the body after receiving HTTP headers is still a connection loss.
      if (response.ok && !(error instanceof SyntaxError)) throw error;
      data = {};
    }
    if (!response.ok) {
      throw new StatusError(data.error || data.detail || (response.status === 401
        ? "登录已失效，请重新登录后继续检查楼盘" : `楼盘检查请求失败（${response.status}）`), response.status >= 500);
    }
    if (!["idle", "queued", "processing", "complete", "failed"].includes(data.state)) {
      throw new StatusError("楼盘检查状态异常，请稍后重试");
    }
    return data as MappingStatus;
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", abort);
  }
}

export function mappingStatus(taskId: string, signal: AbortSignal, restore = false): Promise<MappingStatus> {
  return statusRequest(`/api/tasks/${encodeURIComponent(taskId)}/mapping${restore ? "?restore=true" : ""}`, signal);
}

function wait(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(new DOMException("已停止查询", "AbortError")); };
    const timer = setTimeout(() => { signal.removeEventListener("abort", abort); resolve(); }, 1500);
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
  });
}

export async function recoverMappingStatus(taskId: string, progress: (stage: string) => void,
  signal: AbortSignal): Promise<MappingStatus> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await mappingStatus(taskId, signal, true);
    } catch (error) {
      if (signal.aborted || (error instanceof StatusError && !error.retryable)) throw error;
      if (attempt >= 4) throw new Error("暂时无法恢复楼盘检查进度，请恢复网络后刷新页面继续");
      progress("连接暂时中断，正在恢复楼盘检查");
      await wait(signal);
    }
  }
}

export async function waitForMapping(taskId: string, initial: MappingStatus | undefined,
  progress: (stage: string) => void, signal: AbortSignal, expectedMapping?: Record<string, string>): Promise<MappingResponse> {
  let status = initial;
  let failures = 0;
  while (true) {
    signal.throwIfAborted();
    if (status) {
      if (expectedMapping && status.state !== "idle") {
        const canonical = (value: Record<string, unknown>) => JSON.stringify(Object.keys(value).sort().map((key) => [key, value[key]]));
        if (!status.mapping || canonical(status.mapping) !== canonical(expectedMapping)) {
          throw new Error("本次字段映射尚未提交成功，请检查网络后再次确认映射");
        }
      }
      if (status.state === "failed") throw new Error(status.error || "楼盘检查失败，请重试");
      if (status.state === "idle") throw new Error("楼盘检查尚未启动，请再次点击确认映射");
      if (status.state === "complete") {
        if (!status.result) throw new Error("楼盘检查结果缺失，请重试");
        return status.result;
      }
      progress(`${status.stage || "正在检查楼盘"}${status.total ? `（${status.completed || 0}/${status.total}）` : ""}`);
      await wait(signal);
    }
    try {
      status = await mappingStatus(taskId, signal);
      failures = 0;
    } catch (error) {
      if (signal.aborted) throw error;
      if (error instanceof StatusError && !error.retryable) throw error;
      if (++failures >= 5) throw new Error("暂时无法获取楼盘检查进度。请恢复网络后再次点击确认映射，将继续查询已有任务");
      progress("连接暂时中断，正在重新获取检查进度");
      status = undefined;
      await wait(signal);
    }
  }
}

export async function checkMapping(taskId: string, mapping: Record<string, string>,
  progress: (stage: string) => void, signal: AbortSignal): Promise<MappingResponse> {
  progress("正在提交楼盘检查");
  let status: MappingStatus | undefined;
  try {
    status = await statusRequest("/api/mapping?background=true", signal, { taskId, mapping });
  } catch (error) {
    if (signal.aborted || (error instanceof StatusError && !error.retryable)) throw error;
    // A lost acknowledgement does not mean the job failed. Query it, never blindly resubmit.
    progress("正在确认后台检查状态");
  }
  return waitForMapping(taskId, status, progress, signal, mapping);
}
