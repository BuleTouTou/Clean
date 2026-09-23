import type { UploadResponse } from "./api";

interface UploadStatus {
  state: "idle" | "receiving" | "queued" | "processing" | "complete" | "failed";
  stage: string;
  result?: UploadResponse;
  error?: string;
}

class UploadRequestError extends Error {
  constructor(message: string, readonly retryable = false) { super(message); }
}

function delay(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(new DOMException("已取消", "AbortError")); };
    const timer = setTimeout(() => { signal.removeEventListener("abort", abort); resolve(); }, 1000);
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
  });
}

// Send binary bytes directly: never serialize File as JSON or Base64.
function receive(taskId: string, file: File, progress: (stage: string) => void, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let settled = false;
    const abort = () => xhr.abort();
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true;
      signal.removeEventListener("abort", abort);
      if (error) reject(error); else resolve();
    };
    xhr.open("POST", "/api/upload");
    xhr.timeout = 10 * 60 * 1000;
    xhr.setRequestHeader("Content-Type", file.type || "application/octet-stream");
    xhr.setRequestHeader("X-Task-Id", taskId);
    xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
    xhr.setRequestHeader("Prefer", "respond-async");
    xhr.upload.onprogress = (event) => {
      progress(event.lengthComputable ? `正在上传文件 ${Math.round(event.loaded / event.total * 100)}%` : "正在上传文件");
    };
    xhr.upload.onload = () => progress("文件已发送，等待服务受理");
    xhr.onload = () => {
      if (xhr.status === 202 || xhr.status === 200) return finish();
      let error = "";
      try { const data = JSON.parse(xhr.responseText); error = data.error || data.detail || ""; } catch { /* gateway may return HTML */ }
      finish(new UploadRequestError(error || (xhr.status === 401 ? "登录已失效，请重新登录" : `上传请求被拒绝（${xhr.status}），请检查文件或当前批次`), xhr.status === 0 || xhr.status >= 500));
    };
    xhr.onerror = () => finish(new UploadRequestError("上传连接中断，正在确认已有上传进度", true));
    xhr.ontimeout = () => finish(new UploadRequestError("上传回执超时，正在查询已有上传进度", true));
    xhr.onabort = () => finish(signal.aborted ? new DOMException("已取消", "AbortError") : new UploadRequestError("上传连接中断，正在确认已有上传进度", true));
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) return finish(new DOMException("已取消", "AbortError"));
    xhr.send(new Blob([file], { type: file.type || "application/octet-stream" }));
  });
}

async function uploadStatus(taskId: string, signal: AbortSignal): Promise<UploadStatus> {
  signal.throwIfAborted();
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, 15_000);
  try {
    const response = await fetch(`/api/tasks/${encodeURIComponent(taskId)}/upload`, {
      credentials: "same-origin", signal: controller.signal,
    });
    let data;
    try {
      data = await response.json();
    } catch (error) {
      // Headers alone do not mean the status body arrived. Retry a lost body.
      if (response.ok) throw error;
      data = {};
    }
    if (!response.ok) {
      throw new UploadRequestError(data?.error || data?.detail || (response.status === 401
        ? "登录已失效，请重新登录后恢复上传进度" : `上传状态查询失败（${response.status}）`), response.status >= 500);
    }
    if (!data || !["idle", "receiving", "queued", "processing", "complete", "failed"].includes(data.state)) {
      throw new UploadRequestError("上传状态异常，请稍后恢复上传进度", true);
    }
    return data as UploadStatus;
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", abort);
  }
}

export async function pollUpload(taskId: string, progress: (stage: string) => void,
  signal: AbortSignal, expectedName?: string): Promise<UploadResponse> {
  const deadline = Date.now() + 10 * 60 * 1000;
  let failures = 0;
  while (Date.now() < deadline) {
    signal.throwIfAborted();
    let status: UploadStatus;
    try {
      status = await uploadStatus(taskId, signal);
    } catch (error) {
      if (signal.aborted) throw error;
      if (error instanceof UploadRequestError && !error.retryable) throw error;
      if (++failures >= 5) throw new Error("暂时无法获取上传进度，请恢复网络后点击“恢复上传进度”继续查询已有任务");
      progress("连接暂时中断，正在恢复上传进度");
      await delay(signal);
      continue;
    }
    failures = 0;
    progress(status.stage || "正在后台识别文件");
    if (status.state === "complete") {
      if (!status.result) throw new Error("上传结果缺失，请稍后恢复上传进度");
      if (expectedName !== undefined && status.result.received?.name !== expectedName) {
        throw new Error("上传结果与所选文件不一致，请核对当前批次和文件名称");
      }
      return status.result;
    }
    if (status.state === "failed") throw new Error(status.error || "文件接收、识别或保存失败，请重新选择文件；若仍失败请联系管理员");
    if (status.state === "idle") throw new Error("服务器尚未接收文件，请确认网络后重新选择文件上传");
    await delay(signal);
  }
  throw new Error("后台处理已超过 10 分钟，请点击“恢复上传进度”继续查询已有任务；文件不会重复上传");
}

export async function uploadFile(taskId: string, file: File, progress: (stage: string) => void, signal: AbortSignal): Promise<UploadResponse> {
  if (file.size > 100 * 1024 * 1024) throw new Error("文件超过 100 MiB，请拆分后上传");
  progress("正在上传文件");
  try {
    await receive(taskId, file, progress, signal);
  } catch (error) {
    if (signal.aborted || !(error instanceof UploadRequestError) || !error.retryable) throw error;
    // An absent receipt cannot establish failure. Never resend the file here.
    progress("正在确认已有上传进度");
  }
  return pollUpload(taskId, progress, signal, file.name);
}
