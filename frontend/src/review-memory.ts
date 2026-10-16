import { fetchJsonWithProgress } from "./response";
export interface MemoryGroup { id: string; name: string; revision: number; }
export interface MemoryRecord { id: string; stage: string; raw: string; value: string; mode: string; evidence: string; sourceTask: string; sourceName: string; actor: string; confirmedAt: string; estateId: string; estateName?: string; disabled: boolean; rowCount: number; }
export interface MemorySnapshot { groupId?: string; groupName?: string; revision?: number; used: MemoryRecord[]; conflicts: Record<string,string>; confirmedRecords: MemoryRecord[]; }
export async function memoryRequest<T>(path: string, body?: unknown, method = "POST"): Promise<T> {
  const { response, data } = await fetchJsonWithProgress("/api/review-memory" + path, { credentials: "same-origin", ...(body !== undefined ? {method,body: JSON.stringify(body),headers:{"Content-Type":"application/json"}} : {}) },undefined,30_000);
  if (!response.ok) throw new Error(data.detail || data.error || "确认记忆读取失败，请重试");
  return data as T;
}
