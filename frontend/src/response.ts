/** A request may take longer than the idle timeout while data keeps arriving. */
export async function fetchJsonWithProgress(url: string, options: RequestInit = {},
  progress?: (bytes: number) => void, idleTimeoutMs = 15_000): Promise<{ response: Response; data: any }> {
  const signal = options.signal;
  signal?.throwIfAborted();
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener("abort", abort, { once: true });
  let timer: ReturnType<typeof setTimeout>;
  const touch = () => { clearTimeout(timer); timer = setTimeout(abort, idleTimeoutMs); };
  touch();
  try {
    const response = await fetch(url, { ...options, signal: controller.signal });
    touch();
    let data;
    try {
      if (!response.body) data = await response.json();
      else {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        const parts: string[] = [];
        let bytes = 0;
        try {
          while (true) {
            const item = await reader.read();
            if (item.done) break;
            touch();
            bytes += item.value.byteLength;
            parts.push(decoder.decode(item.value, { stream: true }));
            progress?.(bytes);
          }
          parts.push(decoder.decode());
        } finally { reader.releaseLock(); }
        data = JSON.parse(parts.join(""));
      }
    } catch (error) {
      if (response.ok) throw error;
      data = {};
    }
    return { response, data };
  } finally {
    clearTimeout(timer!);
    signal?.removeEventListener("abort", abort);
  }
}

export function connectionError(error: unknown): string | undefined {
  if (error instanceof Error && (error.name === "AbortError" ||
    /NetworkError|Failed to fetch|Load failed|fetch failed/i.test(error.message))) {
    return "连接暂时中断，已保留本页选择。请重试当前操作，无需重新上传文件。";
  }
}
