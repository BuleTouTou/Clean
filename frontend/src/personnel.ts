import type { ExportResponse } from './api';
import { fetchJsonWithProgress, connectionError } from './response';
export interface Person { key: string; name: string; id: string; dept: string; row: number; sheet: string }
export interface PersonnelFile { name: string; sha256: string; sheet: string; headerRow: number; at: string; actor: string }
export interface PersonnelRule { name: string; id: string; dept: string; key: string; active: boolean; actor: string; at: string }
export interface PersonnelGroup {
  id: string; name: string; source: string; revision: number; updatedAt: string;
  files: Record<string, PersonnelFile>; counts: Record<string, number>;
  data?: { roster: Person[]; departments: Record<string, string[]>; assignments: Record<string, PersonnelRule>; aliases: Record<string, PersonnelRule> };
  history?: { revision: number; action: string; actor: string; at: string }[];
}
export interface PersonnelUpload { id: string; name: string; kind: string; headerRow: number; sheets: { name: string; headers: string[]; rows: number; hidden: boolean }[] }
export interface RolePosition { row: number; sheet: string; houseId: string; estate: string; role: string; original: Record<string,string>; final: Record<string,string|number|null>; status: string; issues: string[]; method: string }
export interface RoleGroup { key: string; name: string; sourceId: string; identityConflict: boolean; roles: string[]; positions: number; houseCount: number; estateCount: number; issues: string[]; records: RolePosition[]; target: string|null; statuses: string[]; needsAssignment?: boolean; needsAction?: boolean }
export interface RoleAnalysis { groups: RoleGroup[]; total: number; page: number; pageSize: number; groupId: string|null; groupName: string|null; revision: number|null; analysisVersion: number; counts: Record<string,number>; missingRoster: boolean; missingDepartments: boolean; departmentGaps?: string[]; export?: ExportResponse|null }
export interface Replacement { groupKey: string; targetKey: string; analysisVersion: number; revision: number; persist: boolean; confirm: boolean; requestKey: string }
export interface BatchReplacement { groupKeys: string[]; targetKey: string; analysisVersion: number; revision: number; persist: boolean; requestKey: string }
export type BatchReplacementResult = RoleAnalysis & { affectedHouses: number; affectedPositions: number; affectedNames: number };
export async function personnelRequest<T>(url: string, options: RequestInit = {}): Promise<T> {
  try {
    const { response, data } = await fetchJsonWithProgress(url, { ...options, credentials: 'same-origin', headers: options.body instanceof FormData ? options.headers : { 'Content-Type': 'application/json', ...options.headers } }, undefined, 120_000);
    if (!response.ok) throw new Error(data.error || data.detail || `请求失败（${response.status}）`);
    return data as T;
  } catch (error) { const message = connectionError(error); if (message) throw new Error(message); throw error; }
}
const json = (body: unknown, method='POST'): RequestInit => ({ method, body: JSON.stringify(body) });
export const personnel = {
  current: () => personnelRequest<PersonnelGroup>('/api/personnel/current', json({})),
  groups: () => personnelRequest<{ items: PersonnelGroup[] }>('/api/personnel/groups'),
  group: (id: string) => personnelRequest<PersonnelGroup>(`/api/personnel/groups/${encodeURIComponent(id)}`),
  create: (name: string, source: string) => personnelRequest<PersonnelGroup>('/api/personnel/groups', json({ name, source })),
  upload: (kind: 'roster'|'departments', file: File) => { const body=new FormData(); body.append('file',file); return personnelRequest<PersonnelUpload>(`/api/personnel/uploads/${kind}`, { method: 'POST', body }); },
  uploadInfo: (id: string, sheet: string, row: number) => personnelRequest<PersonnelUpload>(`/api/personnel/uploads/${id}?${new URLSearchParams({ sheet, headerRow: String(row) })}`),
  commit: (id: string, body: unknown) => personnelRequest<PersonnelGroup>(`/api/personnel/groups/${id}/imports`, json(body)),
  staff: (id: string, q: string, revision?: number|null, page=1) => personnelRequest<{ items: Person[]; total: number }>(`/api/personnel/groups/${id}/staff?${new URLSearchParams({ q, page:String(page), ...(revision ? { revision:String(revision) } : {}) })}`),
  rule: (id: string, body: unknown) => personnelRequest<PersonnelGroup>(`/api/personnel/groups/${id}/rules`, json(body,'PUT')),
  prepare: (task: string) => personnelRequest<RoleAnalysis>(`/api/tasks/${task}/roles/prepare`, json({})),
  analyze: (task: string, groupId?: string, revision?: number) => personnelRequest<RoleAnalysis>(`/api/tasks/${task}/roles/analyze`, json({ groupId, revision })),
  roles: (task: string, q='', pending=true, page=1, roles: string[]=[]) => {
    const query=new URLSearchParams({ q, pending:String(pending), page:String(page) });
    for(const role of roles)query.append('roles',role);
    return personnelRequest<RoleAnalysis>(`/api/tasks/${task}/roles?${query}`);
  },
  replace: (task: string, body: Replacement) => personnelRequest<RoleAnalysis & { affectedHouses:number; affectedPositions:number }>(`/api/tasks/${task}/roles/replace`, json(body)),
  replaceBatch: (task: string, body: BatchReplacement) => personnelRequest<BatchReplacementResult>(`/api/tasks/${task}/roles/replace-batch`, json(body)),
  exportRoles: (task:string, body:unknown) => personnelRequest<ExportResponse>(`/api/tasks/${task}/roles/export`, json(body)),
  positions: (task: string, groupKey: string, page=1) => personnelRequest<{ items: RolePosition[]; total:number }>(`/api/tasks/${task}/roles/positions?${new URLSearchParams({ groupKey, page:String(page) })}`),
};
export function ruleLabel(key: string): string { try { const parsed=JSON.parse(key); if (Array.isArray(parsed)) return parsed[0]+(parsed[1] ? `（原工号 ${parsed[1]}）` : ''); } catch {} return key; }
// A retry of an unchanged draft keeps its request key, including after network interruption.
export function requestKeys() { const keys = new Map<string,string>(); return (body: unknown) => { const signature=JSON.stringify(body); let key=keys.get(signature); if (!key) { key=crypto.randomUUID(); keys.set(signature,key); } return key; }; }
