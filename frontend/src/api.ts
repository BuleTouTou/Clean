import * as generated from "./generated/services/general";
import type { UnitJobStatus, UnitReviewPage, UnitReviewDetail, UnitConfirmationRequest, UnitConfirmationResult } from "./generated/components";
export type { UnitReviewItem, UnitReviewDetail, UnitSummary, UnitConfirmation } from "./generated/components";
import { uploadFile } from "./upload";
import { connectionError, fetchJsonWithProgress } from "./response";

export type BatchKind = "sale" | "rent";
export interface SheetInfo { name: string; hidden: boolean; rows: number | null; cols: number; headerRow: number; preview: string[][]; previewLimited?: boolean; }
export interface MappingSuggestion { source: string; target: string; confidence: number; reason: string; samples: string[]; }
export interface UploadResponse { sheets: SheetInfo[]; received: { name: string; size: number; sizeMB: number }; }
export interface SelectSheetResponse { targets: string[]; suggestions: MappingSuggestion[]; rows: number; }
export type EstateSelectionMethod = "manual" | "batch-all" | "batch-compatible" | "batch-manual";
export interface EstateReviewBuilding { key: string; rawBuilding: string; rows: number[]; candidateIds: string[]; }
export interface EstateReviewCandidate {
  id: string;
  outputName: string;
  estate: string;
  phase: string;
  district: string;
  businessArea: string;
  score: number;
  compatibleBuildingKeys: string[];
  uniqueBuildingKeys: string[];
  unknownBuildingKeys: string[];
  coverageCount: number;
  uniqueCoverageCount: number;
  conflictCount: number;
  districtConflict?: boolean;
  canApplyAll: boolean;
  canApplyCompatible: boolean;
}
export interface EstateReviewGroup {
  key: string;
  raw: string;
  rawVariants: string[];
  sourceDistricts?: string[];
  rows: number[];
  buildings: EstateReviewBuilding[];
  buildingCount: number;
  unresolvedCount: number;
  candidates: EstateReviewCandidate[];
}
export interface MappingResponse { reviews: EstateReviewGroup[]; errors: Array<Record<string, unknown>>; autoCount: number; }
export type BuildingSelectionKind = "dictionary" | "custom" | "unmatched";
export interface BuildingReviewItem { key: string; estate: string; base_estate: string; raw: string; rows: number[]; candidates: string[]; reason: string; selected: string; suggested: string; suggestionBasis?: string; allowCustom: boolean; selectionKind: BuildingSelectionKind | ""; confirmed: boolean; }
export interface BuildingReviewResponse { reviews: BuildingReviewItem[]; }
export interface ReviewWorkflow {
  sheets: SheetInfo[]; sheet: string; headerRow: number; sheetResult: SelectSheetResponse | null;
  mapping: Record<string, string>; estateReviews: EstateReviewGroup[];
  estateSelected: Record<string, string>; estateSelectionMethods: Record<string, EstateSelectionMethod>;
  originalName: string; sourceAvailable: boolean;
}
export interface ExportResponse {
  roleDownloadUrl?: string;
  file: string | null;
  downloadId: string | null;
  ossUrl: string | null;
  downloadUrl: string | null;
  ossObjectKey: string | null;
  report: { 最终输出记录数: number; 阻断异常数量: number; [key: string]: unknown };
  audit: number;
  exceptions: Array<Record<string, unknown>>;
}
export interface ReportItem { id: number; user_id: number | null; owner: { id: number; username: string; name: string } | null; task_id: string; kind: BatchKind; original_name: string; entrust_date: string; started_at: string; completed_at: string; input_rows: number; output_rows: number; blocking_count: number; audit_count: number; source_url: string | null; source_object_key: string | null; output_file: string | null; output_url: string | null; output_object_key: string | null; report: Record<string, unknown>; }
export interface ReportsResponse { items: ReportItem[]; total: number; page: number; pageSize: number; }
export interface UserInfo { id: number; username: string; name: string; role: "admin" | "user"; mustChangePassword: boolean; isActive: boolean; createdAt: string; }

export interface DictionaryUnitRow { building: string; unit: string | number | null; rawCount: number; sourceFields: Record<string, unknown>; }
export interface DictionaryHistoryEvent { id?: number | string; action?: string; actor?: string | { name?: string; username?: string }; createdAt?: string | number; created_at?: string | number; before?: unknown; after?: unknown; [key: string]: unknown; }
export interface DictionaryRecord {
  id: string; candidateId: string; revision: number; name: string; phase: string; district: string; businessArea: string;
  sourceAlias: string; extraAliases: string[]; sourceOverride: string | null; effectiveAliases: string[];
  sourceFields: Record<string, unknown>; active: boolean; rows: DictionaryUnitRow[];
  buildingCount: number; unitCount: number; rawUnitCount: number; history: DictionaryHistoryEvent[]; dictionaryVersion?: number;
  warnings?: DictionaryAliasConflict[];
}
export interface DictionaryGroup { key: string; name: string; district: string; records: DictionaryRecord[]; }
export interface DictionaryResponse {
  items: DictionaryGroup[]; groups?: DictionaryGroup[]; total: number; page: number; pageSize: number; dictionaryVersion: number;
  counts: { estates: number; buildings: number; units: number; rawUnits: number; unassociated: number };
  filters: { districts: string[]; businessAreas: string[]; phases: string[] }; unassociated: DictionaryUnitRow[];
  exactQuery?: boolean; filteredCounts?: { estates: number; buildings: number; units: number };
}
export interface DictionaryAliasConflict {
  key?: string; id?: string; alias?: string; message?: string; name?: string; phase?: string; district?: string;
  related?: Array<{ id?: string; name?: string; phase?: string; district?: string; businessArea?: string }>;
  [key: string]: unknown;
}
export interface DictionaryImportConflict {
  id: string; type: string; message: string; estateId?: string; incomingKey?: string;
  base?: unknown; user?: unknown; incoming?: unknown; extraAliases?: string[]; related?: unknown;
  name?: string; incomingFields?: Record<string, unknown>; sourceRow?: number; rawCount?: number;
  sourceOverride?: string | null; updatedBy?: unknown; updatedAt?: string | number; resolved?: boolean;
}
export interface DictionaryImportPreview {
  id: string; baseVersion: number; summary: Record<string, number>; conflicts: DictionaryImportConflict[];
  changes: Array<Record<string, unknown>>; state: "preview" | "published"; publishedVersion?: number;
}
export interface DictionaryResolution { action: "keep_user" | "use_source" | "manual" | "confirm" | "map" | "new"; value?: string; estateId?: string; }
export interface DictionarySourceVersion {
  id: number; sourceVersion: number | string; createdAt: string | number; action: string; actor: string | { name?: string; username?: string };
  counts?: Record<string, number>; current?: boolean; files?: Record<string, { name?: string; sha256?: string; size?: number }>; [key: string]: unknown;
}
export class DictionaryRequestError extends Error {
  constructor(message: string, public status: number, public detail: { latest?: DictionaryRecord; conflicts?: DictionaryAliasConflict[]; [key: string]: unknown } = {}) {
    super(message); this.name = "DictionaryRequestError";
  }
}

async function dictionaryRequest<T>(url: string, options: RequestInit = {}, idleTimeoutMs = 120_000): Promise<T> {
  try {
    const { response, data } = await fetchJsonWithProgress(url, {
      ...options, credentials: "same-origin",
      headers: options.body instanceof FormData ? options.headers : { "Content-Type": "application/json", ...(options.headers || {}) },
    }, undefined, idleTimeoutMs);
    if (!response.ok) {
      const detail = typeof data.detail === "object" && data.detail ? data.detail : typeof data.error === "object" && data.error ? data.error : {};
      throw new DictionaryRequestError(detail.message || (typeof data.error === "string" ? data.error : typeof data.detail === "string" ? data.detail : `请求失败（${response.status}）`), response.status, detail);
    }
    return data as T;
  } catch (error) {
    const message = connectionError(error);
    if (message) throw new Error(message);
    throw error;
  }
}

async function request<T>(url: string, options: RequestInit = {}): Promise<T> {
  try {
    const { response, data } = await fetchJsonWithProgress(url, {
      ...options,
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    }, undefined, 30_000);
    if (!response.ok) throw new Error(data.error || `请求失败（${response.status}）`);
    return data as T;
  } catch (error) {
    const message = connectionError(error);
    if (message) throw new Error(message);
    throw error;
  }
}

function send<T>(method: PromiseLike<unknown>): Promise<T> {
  return Promise.resolve(method).then((data) => data as T);
}

export const api = {
  login: (username: string, password: string) => request<{ user: UserInfo }>("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) }),
  me: () => request<{ user: UserInfo }>("/api/auth/me"),
  changePassword: (currentPassword: string, newPassword: string) => request<{ ok: boolean; user: UserInfo }>("/api/auth/change-password", { method: "POST", body: JSON.stringify({ currentPassword, newPassword }) }),
  logout: () => request<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
  users: () => request<{ items: UserInfo[] }>("/api/users"),
  createUser: (username: string, name: string, initialPassword: string) => request<{ user: UserInfo }>("/api/users", { method: "POST", body: JSON.stringify({ username, name, initialPassword }) }),
  resetUserPassword: (userId: number, initialPassword: string) => request<{ user: UserInfo }>(`/api/users/${encodeURIComponent(String(userId))}/reset-password`, { method: "POST", body: JSON.stringify({ initialPassword }) }),
  dictionary: (filters: { q: string; district?: string; businessArea?: string; phase?: string; includeInactive?: boolean; page: number; pageSize: number }, signal?: AbortSignal) => {
    const params = new URLSearchParams();
    Object.entries(filters).forEach(([key, value]) => { if (value !== undefined && value !== "") params.set(key, String(value)); });
    return dictionaryRequest<DictionaryResponse>(`/api/dictionary?${params}`, { signal }, 30_000);
  },
  dictionaryRecord: (id: string) => dictionaryRequest<DictionaryRecord>(`/api/dictionary/${encodeURIComponent(id)}`),
  saveDictionaryAliases: (id: string, body: { revision: number; extraAliases: string[]; sourceOverride: string | null; acknowledgedConflicts?: string[] }) => dictionaryRequest<DictionaryRecord>(`/api/dictionary/${encodeURIComponent(id)}/aliases`, { method: "PUT", body: JSON.stringify(body) }),
  undoDictionaryAliasChange: (id: string, eventId: string, revision: number, acknowledgedConflicts: string[] = []) => dictionaryRequest<DictionaryRecord>(`/api/dictionary/${encodeURIComponent(id)}/undo/${encodeURIComponent(eventId)}`, { method: "POST", body: JSON.stringify({ revision, acknowledgedConflicts }) }),
  dictionaryImportPreview: (files: { estateFile?: File; unitFile?: File; useCurrentEstate: boolean; useCurrentUnit: boolean }) => {
    const body = new FormData();
    if (files.estateFile) body.append("estateFile", files.estateFile);
    if (files.unitFile) body.append("unitFile", files.unitFile);
    body.append("useCurrentEstate", String(files.useCurrentEstate)); body.append("useCurrentUnit", String(files.useCurrentUnit));
    return dictionaryRequest<DictionaryImportPreview>("/api/dictionary/imports/preview", { method: "POST", body });
  },
  publishDictionaryImport: (id: string, baseVersion: number, resolutions: Record<string, DictionaryResolution>) => dictionaryRequest<DictionaryImportPreview>(`/api/dictionary/imports/${encodeURIComponent(id)}/publish`, { method: "POST", body: JSON.stringify({ baseVersion, resolutions }) }),
  dictionaryImportDetail: (id: string) => dictionaryRequest<DictionaryImportPreview>(`/api/dictionary/imports/${encodeURIComponent(id)}`),
  refreshDictionaryImport: (id: string) => dictionaryRequest<DictionaryImportPreview>(`/api/dictionary/imports/${encodeURIComponent(id)}/refresh`, { method: "POST" }),
  dictionaryVersions: () => dictionaryRequest<{ items: DictionarySourceVersion[] }>("/api/dictionary/versions"),
  restoreDictionaryPreview: (id: number) => dictionaryRequest<DictionaryImportPreview>(`/api/dictionary/versions/${encodeURIComponent(String(id))}/restore-preview`, { method: "POST" }),
  status: () => send<Record<string, unknown>>(generated.getStatus()),
  createTask: (kind: BatchKind, memoryEnabled = false, sourceGroupId?: string) => request<{ taskId: string; headers: string[]; unitRulesEnabled?: boolean }>("/api/task", { method: "POST", body: JSON.stringify({ kind, memoryEnabled, sourceGroupId }) }),
  upload: uploadFile,
  selectSheet: (taskId: string, sheet: SheetInfo) => send<SelectSheetResponse>(generated.selectSheet({ data: { taskId, sheet: sheet.name, headerRow: sheet.headerRow } })),
  mapping: (taskId: string, mapping: Record<string, string>) => send<MappingResponse>(generated.saveMapping({ params: {}, data: { taskId, mapping } })),
  searchEstateDictionary: (taskId: string, groupKey: string, query: string, page = 1) => request<{ items: EstateReviewCandidate[]; total: number; page: number; pageSize: number }>(`/api/tasks/${encodeURIComponent(taskId)}/estate-dictionary?${new URLSearchParams({ groupKey, q: query, page: String(page) })}`),
  addEstateCandidate: (taskId: string, groupKey: string, candidateId: string) => request<{ group: EstateReviewGroup }>(`/api/tasks/${encodeURIComponent(taskId)}/estate-candidates`, { method: "POST", body: JSON.stringify({ groupKey, candidateId }) }),
  review: (taskId: string, selected: Record<string, string>, entrustDate: string, selectionMethods: Record<string, EstateSelectionMethod> = {}) => send<{ ok: boolean }>(generated.reviewEstate({ data: { taskId, selected, selectionMethods, entrustDate } })),
  buildingReview: (taskId: string, selected: Record<string, string>, selectionMethods: Record<string, EstateSelectionMethod> = {}) => send<BuildingReviewResponse>(generated.reviewBuilding({ data: { taskId, selected, selectionMethods } })),
  savedBuildingReview: (taskId: string) => request<BuildingReviewResponse & { kind: BatchKind; entrustDate: string; workflow?: ReviewWorkflow; lastExport?: ExportResponse | null; unitRulesEnabled?: boolean; unitAnalysisReady?: boolean; manualReviewComplete?: boolean; roleReady?: boolean; roleExport?: ExportResponse | null }>(`/api/tasks/${encodeURIComponent(taskId)}/building-review`),
  buildingConfirm: (taskId: string, selected: Record<string, string>, entrustDate: string, buildingSelectionKinds: Record<string, BuildingSelectionKind>) => send<{ ok: boolean }>(generated.confirmBuilding({ data: { taskId, selected, entrustDate, buildingSelectionKinds } })),
  analyzeUnits: (taskId: string) => send<UnitJobStatus>(generated.analyzeUnits({ pathParams: { task_id: taskId } })),
  unitStatus: (taskId: string) => send<UnitJobStatus>(generated.getUnitAnalysisStatus({ pathParams: { task_id: taskId }, cacheFor: 0 })),
  refreshUnitDictionary: (taskId: string) => send<{ changed: boolean }>(generated.refreshUnitDictionary({ pathParams: { task_id: taskId } })),
  unitReview: (taskId: string, q: string, state: "pending" | "auto" | "manual" | "all", page: number) => send<UnitReviewPage>(generated.getUnitReview({ pathParams: { task_id: taskId }, params: { q, state, page, pageSize: 20 }, cacheFor: 0 })),
  unitDetail: (taskId: string, key: string) => send<UnitReviewDetail>(generated.getUnitReviewDetail({ pathParams: { task_id: taskId, key }, cacheFor: 0 })),
  confirmUnits: (taskId: string, data: UnitConfirmationRequest) => send<UnitConfirmationResult>(generated.confirmUnits({ pathParams: { task_id: taskId }, data })),
  export: (taskId: string, cleanOnly: boolean) => send<ExportResponse>(generated.exportTask({ data: { taskId, cleanOnly } })),
  reports: (page: number, pageSize: number, kind?: BatchKind, ownerSearch?: string) => send<ReportsResponse>(generated.listReports({ params: { page, pageSize, ...(kind ? { kind } : {}), ...(ownerSearch ? { ownerSearch } : {}) } })),
};
