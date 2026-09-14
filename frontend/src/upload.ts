import type { UploadResponse } from "./api";

interface UploadStatus {
  state: "idle" | "queued" | "processing" | "complete" | "failed";
  stage: string;
  result?: UploadResponse;
  error?: string;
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
    const abort = () => xhr.abort();
    const finish = (error?: Error) => {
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
      if (xhr.status === 202) return finish();
      let error = "";
      try { const data = JSON.parse(xhr.responseText); error = data.error || data.detail || ""; } catch { /* gateway may return HTML */ }
      finish(new Error(error || (xhr.status === 401 ? "登录已失效，请重新登录" : `上传失败（${xhr.status}），请重新创建批次后重试`)));
    };
    xhr.onerror = () => finish(new Error("上传连接中断，请检查网络后重新创建批次重试"));
    xhr.ontimeout = () => finish(new Error("上传超时，请检查网络或拆分文件后重新创建批次重试"));
    xhr.onabort = () => finish(new DOMException("已取消", "AbortError"));
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) return finish(new DOMException("已取消", "AbortError"));
    xhr.send(new Blob([file], { type: file.type || "application/octet-stream" }));
  });
}

export async function uploadFile(taskId: string, file: File, progress: (stage: string) => void, signal: AbortSignal): Promise<UploadResponse> {
  if (file.size > 100 * 1024 * 1024) throw new Error("文件超过 100 MiB，请拆分后上传");
  progress("正在上传文件");
  await receive(taskId, file, progress, signal);
  const deadline = Date.now() + 10 * 60 * 1000;
  let failures = 0;
  while (Date.now() < deadline) {
    await delay(signal);
    let response: Response;
    try {
      response = await fetch(`/api/tasks/${encodeURIComponent(taskId)}/upload`, { credentials: "same-origin", signal });
    } catch (error) {
      if (signal.aborted) throw error;
      if (++failures >= 3) throw new Error("文件已接收，但状态连接中断。请稍后重新创建批次再上传");
      progress("文件已接收，正在重新连接识别状态");
      continue;
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || data.detail || `状态查询失败（${response.status}）`);
    failures = 0;
    const status = data as UploadStatus;
    progress(status.stage || "正在后台识别文件");
    if (status.state === "complete" && status.result) return status.result;
    if (status.state === "failed") throw new Error(status.error || "文件识别失败，请重新选择文件");
    if (status.state === "idle") throw new Error("批次已失效，请重新创建批次后上传");
  }
  throw new Error("后台识别超过 10 分钟，请联系管理员检查；文件不会自动重复上传");
}
