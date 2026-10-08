import type { UnitJobStatus, UnitSummary } from "./generated/components";

type UnitAnalysisApi = {
  unitStatus: (taskId: string) => Promise<UnitJobStatus>;
  analyzeUnits: (taskId: string) => Promise<UnitJobStatus>;
};

function pause(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(signal.reason); };
    const timer = setTimeout(() => { signal.removeEventListener("abort", abort); resolve(); }, 700);
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
  });
}

export async function automaticUnitAnalysis(api: UnitAnalysisApi, taskId: string,
  progress: (job: UnitJobStatus) => void, signal: AbortSignal,
  wait: (signal: AbortSignal) => Promise<void> = pause): Promise<UnitSummary> {
  signal.throwIfAborted();
  let job = await api.unitStatus(taskId);
  signal.throwIfAborted();
  if (job.state === "idle" || job.state === "failed") {
    try { job = await api.analyzeUnits(taskId); }
    catch (error) {
      signal.throwIfAborted();
      // A lost submission response may already have started the job. Read it back once.
      job = await api.unitStatus(taskId);
      if (job.state === "idle" || job.state === "failed") throw error;
    }
  }
  const deadline = Date.now() + 10 * 60 * 1000;
  while (true) {
    signal.throwIfAborted();
    progress(job);
    if (job.state === "complete") {
      if (!job.summary) throw new Error("单元处理结果缺失，请重试");
      return job.summary;
    }
    if (job.state === "failed") throw new Error(job.error || "自动处理单元失败，请重试");
    if (!["queued", "processing"].includes(job.state)) throw new Error("单元处理状态异常，请重试");
    if (Date.now() >= deadline) throw new Error("单元处理仍在进行，请刷新页面恢复进度");
    await wait(signal);
    signal.throwIfAborted();
    job = await api.unitStatus(taskId);
  }
}
