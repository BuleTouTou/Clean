<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { connectionError } from "../response";
import { useRoute } from "vue-router";
import { authState } from "../auth";
import MemorySource from "../components/MemorySource.vue";
import MemoryStatus from "../components/MemoryStatus.vue";
import RoleReview from "../components/RoleReview.vue";
import { exportByRoleMode, stepAfterCleaning, type RoleExportMode } from "../role-export";
import { personnel, requestKeys } from "../personnel";
import UnitReview from "../components/UnitReview.vue";
import UnitAnalysis from "../components/UnitAnalysis.vue";
import EstateDictionarySearch from "../components/EstateDictionarySearch.vue";
import { checkMapping, recoverMappingStatus, waitForMapping } from "../mapping";
import { pollUpload } from "../upload";
import { useMutation, useQuery, useQueryClient } from "@tanstack/vue-query";
import {
  NAlert,
  NButton,
  NCard,
  NCollapse,
  NCollapseItem,
  NDatePicker,
  NInput,
  NModal,
  NPagination,
  NRadio,
  NRadioGroup,
  NResult,
  NSelect,
  NSpace,
  NSpin,
  NTag,
  useMessage,
} from "naive-ui";
import {
  api,
  type BatchKind,
  type BuildingReviewItem,
  type BuildingSelectionKind,
  type EstateReviewBuilding,
  type EstateReviewCandidate,
  type EstateReviewGroup,
  type EstateSelectionMethod,
  type ExportResponse,
  type SheetInfo,
} from "../api";

defineOptions({ name: "CleaningWorkspace" });

const message = useMessage();
const route = useRoute();
const queryClient = useQueryClient();
const workspaceUserId = authState.user?.id;
let disposed = false;
const workspaceAvailable = () => !disposed && authState.user?.id === workspaceUserId;
const kind = ref<BatchKind | null>(null);
const activeKind = ref<BatchKind | null>(null);
const selectedSheetKey = ref("");
const mappingSnapshot = ref<string | null>(null);
const estateSnapshot = ref<string | null>(null);
const originalName = ref("");
const sourceAvailable = ref(false);
const taskId = ref("");
const memoryEnabled = ref(true);
const memoryGroup = ref("");
const unitRulesEnabled = ref(false);
const unitSummary = ref<import("../api").UnitSummary | null>(null);
const unitBlocked = ref(false);
const step = ref(1);
const busy = ref(false);
const uploadStage = ref("");
const uploadError = ref("");
const mappingStage = ref("");
const mappingError = ref("");
let uploadController: AbortController | null = null;
let mappingController: AbortController | null = null;
onBeforeUnmount(() => { disposed = true; uploadController?.abort(); mappingController?.abort(); });
const file = ref<File | null>(null);
const sheets = ref<SheetInfo[]>([]);
const targets = ref<string[]>([]);
const suggestions = ref<Awaited<ReturnType<typeof api.selectSheet>>["suggestions"]>([]);
const mapping = ref<Record<string, string>>({});
const estateReviews = ref<EstateReviewGroup[]>([]);
const estateSelected = ref<Record<string, string>>({});
const estateSelectionMethods = ref<Record<string, EstateSelectionMethod>>({});
const estatePage = ref(1);
const estatePageSize = 10;
const estateFilter = ref("");
const filteredEstateReviews = computed(() => {
  const query = estateFilter.value.trim().toLocaleLowerCase();
  return query ? estateReviews.value.filter((group) => group.raw.toLocaleLowerCase().includes(query)) : estateReviews.value;
});
const visibleEstateReviews = computed(() => filteredEstateReviews.value.slice((estatePage.value - 1) * estatePageSize, estatePage.value * estatePageSize));
watch(estateFilter, () => { estatePage.value = 1; });
watch(() => filteredEstateReviews.value.length, (count) => { estatePage.value = Math.min(estatePage.value, Math.max(1, Math.ceil(count / estatePageSize))); });
const buildingReviews = ref<BuildingReviewItem[]>([]);
const buildingSelected = ref<Record<string, string>>({});
const buildingKinds = ref<Record<string, BuildingSelectionKind>>({});
const buildingConfirmed = ref<Record<string, boolean>>({});
const REVIEW_TASK_KEY = "clean-building-review-task";
const MAPPING_TASK_KEY = "clean-mapping-task";
const UPLOAD_TASK_KEY = "clean-upload-task";
const uploadCanResume = ref(false);
const entrustDate = ref(Date.now());
const exportResult = ref<ExportResponse | null>(null);
const legacyRoleFlow = ref(false);
const roleMode = ref<RoleExportMode | null>(null);
const ROLE_MODE_KEY = "housing-cleaner-role-export-mode";
function savedRoleMode(id: string): RoleExportMode | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(ROLE_MODE_KEY) || "null");
    return saved?.taskId === id && ["original", "complete"].includes(saved.mode) ? saved.mode : null;
  } catch { return null; }
}
function chooseRoleMode(mode: RoleExportMode) {
  roleMode.value = mode;
  sessionStorage.setItem(ROLE_MODE_KEY, JSON.stringify({ taskId: taskId.value, mode }));
  step.value = stepAfterCleaning(legacyRoleFlow.value, mode);
}
const roleDrafts = ref<Record<string,string|null>>({});
const getRoleExportKey = requestKeys();
const showCompletionModal = ref(false);
const UNMATCHED_ESTATE = "__unmatched_estate__";

useQuery({
  queryKey: ["status"],
  queryFn: () => api.status(),
  staleTime: 30_000,
});

const createTaskMutation = useMutation({ mutationFn: (value: BatchKind) => api.createTask(value, value === "sale" && memoryEnabled.value, memoryGroup.value || undefined) });
const uploadMutation = useMutation({ mutationFn: ({ id, source, signal }: { id: string; source: File; signal: AbortSignal }) => api.upload(id, source, (stage) => { uploadStage.value = stage; }, signal) });
const selectSheetMutation = useMutation({ mutationFn: ({ id, sheet }: { id: string; sheet: SheetInfo }) => api.selectSheet(id, sheet) });
const buildingReviewMutation = useMutation({ mutationFn: ({ id, value, methods }: { id: string; value: Record<string, string>; methods: Record<string, EstateSelectionMethod> }) => api.buildingReview(id, value, methods) });
const buildingConfirmMutation = useMutation({ mutationFn: ({ id, value, date, kinds }: { id: string; value: Record<string, string>; date: string; kinds: Record<string, BuildingSelectionKind> }) => api.buildingConfirm(id, value, date, kinds) });

function resetTask() {
  legacyRoleFlow.value = false;
  mappingController?.abort();
  uploadController?.abort();
  sessionStorage.removeItem(UPLOAD_TASK_KEY);
  uploadCanResume.value = false;
  sessionStorage.removeItem(MAPPING_TASK_KEY);
  mappingStage.value = "";
  mappingError.value = "";
  sessionStorage.removeItem(REVIEW_TASK_KEY);
  uploadError.value = "";
  taskId.value = "";
  unitRulesEnabled.value = false;
  unitSummary.value = null;
  step.value = 1;
  file.value = null;
  sheets.value = [];
  suggestions.value = [];
  mapping.value = {};
  estateReviews.value = [];
  estateSelected.value = {};
  estateSelectionMethods.value = {};
  buildingReviews.value = [];
  buildingSelected.value = {};
  buildingKinds.value = {};
  buildingConfirmed.value = {};
  exportResult.value = null;
  roleDrafts.value = {};
  roleMode.value = null;
  sessionStorage.removeItem(ROLE_MODE_KEY);
  activeKind.value = null;
  selectedSheetKey.value = "";
  mappingSnapshot.value = null;
  estateSnapshot.value = null;
  originalName.value = "";
  sourceAvailable.value = false;
  showCompletionModal.value = false;
}

function startNewTask() {
  resetTask();
  kind.value = null;
  targets.value = [];
  entrustDate.value = Date.now();
}

function recordSnapshot(value: Record<string, string>): string {
  return JSON.stringify(Object.entries(value).sort(([a], [b]) => a.localeCompare(b)));
}

function currentEstateSnapshot(): string {
  return JSON.stringify([recordSnapshot(estateSelected.value), recordSnapshot(estateSelectionMethods.value)]);
}

function clearReviews() {
  roleMode.value = null;
  sessionStorage.removeItem(ROLE_MODE_KEY);
  estatePage.value = 1;
  estateFilter.value = "";
  estateReviews.value = [];
  estateSelected.value = {};
  estateSelectionMethods.value = {};
  mappingSnapshot.value = null;
  estateSnapshot.value = null;
  loadBuildingReviews([]);
  exportResult.value = null;
  roleDrafts.value = {};
  sessionStorage.removeItem(REVIEW_TASK_KEY);
}

function openUnitReview() {
  roleMode.value = null;
  sessionStorage.removeItem(ROLE_MODE_KEY);
  roleDrafts.value = {};
  step.value = 10;
}

function goBack() {
  if (unitBlocked.value) { message.warning("请先完成单元处理，保存或放弃未保存的修改"); return; }
  if (busy.value || exportResult.value) return;
  if (step.value === 7) { step.value = legacyRoleFlow.value ? 5 : 9; return; }
  if (step.value === 10) { step.value = 9; return; }
  if (step.value === 9 || step.value === 6) { step.value = 5; return; }
  if (step.value > 1) step.value -= 1;
}

function errorMessage(error: unknown): string {
  return connectionError(error) || (error instanceof Error ? error.message : "操作失败，请稍后重试");
}

function handleFileChange(event: Event) {
  if (busy.value) return;
  const input = event.target as HTMLInputElement;
  file.value = input.files?.[0] ?? null;
  input.value = "";
  upload();
}

async function createTask() {
  if (!kind.value) return;
  if (taskId.value && kind.value === activeKind.value) {
    step.value = 2;
    return;
  }
  busy.value = true;
  try {
    const result = await createTaskMutation.mutateAsync(kind.value);
    if (!workspaceAvailable()) return;
    resetTask();
    activeKind.value = kind.value;
    taskId.value = result.taskId;
    unitRulesEnabled.value = !!result.unitRulesEnabled;
    step.value = 2;
    message.success("清洗任务已创建");
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    message.error(errorMessage(error));
  } finally {
    busy.value = false;
  }
}

async function upload() {
  if (busy.value || !file.value || !taskId.value) return;
  busy.value = true;
  sheets.value = [];
  selectedSheetKey.value = "";
  targets.value = [];
  suggestions.value = [];
  mapping.value = {};
  originalName.value = "";
  sourceAvailable.value = false;
  clearReviews();
  uploadError.value = "";
  sessionStorage.setItem(UPLOAD_TASK_KEY, JSON.stringify({ id: taskId.value, kind: activeKind.value, name: file.value.name, unitRulesEnabled: unitRulesEnabled.value }));
  uploadCanResume.value = true;
  uploadController = new AbortController();
  try {
    const result = await uploadMutation.mutateAsync({ id: taskId.value, source: file.value, signal: uploadController.signal });
    if (!workspaceAvailable()) return;
    sessionStorage.removeItem(MAPPING_TASK_KEY);
    mappingError.value = "";
    sheets.value = result.sheets;
    originalName.value = result.received.name;
    sourceAvailable.value = true;
    message.success("文件识别完成");
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    uploadError.value = errorMessage(error);
    message.error(errorMessage(error));
  } finally {
    busy.value = false;
    uploadStage.value = "";
    uploadController = null;
  }
}

async function selectSheet(sheet: SheetInfo) {
  if (busy.value) return;
  const key = JSON.stringify([sheet.name, sheet.headerRow]);
  if (selectedSheetKey.value === key) {
    step.value = 3;
    return;
  }
  busy.value = true;
  uploadStage.value = `正在读取“${sheet.name}”的完整数据并统计记录数`;
  try {
    const result = await selectSheetMutation.mutateAsync({ id: taskId.value, sheet });
    if (!workspaceAvailable()) return;
    sessionStorage.removeItem(UPLOAD_TASK_KEY);
    uploadCanResume.value = false;
    sessionStorage.removeItem(MAPPING_TASK_KEY);
    mappingError.value = "";
    clearReviews();
    selectedSheetKey.value = key;
    targets.value = result.targets;
    suggestions.value = result.suggestions;
    mapping.value = Object.fromEntries(result.suggestions.map((item) => [item.source, item.target || "__ignore__"]));
    step.value = 3;
    message.success(`已读取 ${result.rows} 条记录`);
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    message.error(errorMessage(error));
  } finally {
    busy.value = false;
    uploadStage.value = "";
  }
}

async function confirmMapping() {
  if (busy.value) return;
  const snapshot = recordSnapshot(mapping.value);
  if (mappingSnapshot.value === snapshot) {
    step.value = 4;
    return;
  }
  busy.value = true;
  mappingError.value = "";
  mappingController = new AbortController();
  sessionStorage.setItem(MAPPING_TASK_KEY, taskId.value);
  try {
    const result = await checkMapping(taskId.value, { ...mapping.value }, (stage) => { mappingStage.value = stage; }, mappingController.signal);
    if (!workspaceAvailable()) return;
    if (result.errors.length) throw new Error(String(result.errors[0].type || "请检查字段映射"));
    clearReviews();
    mappingSnapshot.value = snapshot;
    estateReviews.value = result.reviews;
    estateSelected.value = {};
    estateSelectionMethods.value = {};
    step.value = 4;
    message.success(`已自动匹配 ${result.autoCount} 个小区`);
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    if (!mappingController.signal.aborted) {
      mappingError.value = errorMessage(error);
      message.error(mappingError.value);
    }
  } finally {
    busy.value = false;
    mappingStage.value = "";
  }
}

function groupBuildingSummary(group: EstateReviewGroup): string {
  const names = group.buildings.map((item) => item.rawBuilding || "栋座为空");
  if (names.length <= 5) return names.join("、");
  return `${names.slice(0, 5).join("、")} +${names.length - 5}`;
}

function updateEstateGroup(group: EstateReviewGroup) {
  // 折叠面板的插槽持有组对象，保留引用以即时更新卡片和逐栋选项。
  const current = estateReviews.value.find((item) => item.key === group.key);
  if (current) Object.assign(current, group);
}

function candidateOptions(group: EstateReviewGroup, building: EstateReviewBuilding) {
  return [
    { label: "暂不匹配", value: UNMATCHED_ESTATE },
    ...group.candidates
    .filter((candidate) => building.candidateIds.includes(candidate.id))
    .map((candidate) => ({
      label: `${candidate.outputName} · ${candidate.district} · ${candidate.businessArea}`,
      value: candidate.id,
    })),
  ];
}

function buildingCandidateState(candidate: EstateReviewCandidate, buildingKey: string): "unique" | "compatible" | "unknown" | "incompatible" {
  if (candidate.uniqueBuildingKeys.includes(buildingKey)) return "unique";
  if (candidate.compatibleBuildingKeys.includes(buildingKey)) return "compatible";
  if (candidate.unknownBuildingKeys.includes(buildingKey)) return "unknown";
  return "incompatible";
}

function selectedCandidate(group: EstateReviewGroup, building: EstateReviewBuilding): EstateReviewCandidate | undefined {
  return group.candidates.find((candidate) => candidate.id === estateSelected.value[building.key]);
}

function buildingStatus(group: EstateReviewGroup, building: EstateReviewBuilding): { label: string; type: "success" | "info" | "warning" | "error" | "default" } {
  if (estateSelected.value[building.key] === UNMATCHED_ESTATE) return { label: "暂不匹配", type: "default" };
  const candidate = selectedCandidate(group, building);
  if (!candidate) return { label: "待确认", type: "warning" };
  const method = estateSelectionMethods.value[building.key] || "manual";
  if (method === "batch-all") return { label: "批量完成", type: "success" };
  if (method === "batch-compatible") return { label: "兼容批量", type: "info" };
  if (method === "batch-manual") return { label: "楼盘已批选，栋座待核验", type: "warning" };
  const state = buildingCandidateState(candidate, building.key);
  return state === "incompatible"
    ? { label: "人工覆盖", type: "warning" }
    : { label: "人工完成", type: "success" };
}

function updateEstateSelection(key: string, value: string | null) {
  if (value === null) {
    delete estateSelected.value[key];
    delete estateSelectionMethods.value[key];
    return;
  }
  estateSelected.value[key] = value;
  if (value === UNMATCHED_ESTATE) delete estateSelectionMethods.value[key];
  else estateSelectionMethods.value[key] = "manual";
}

function applyEstateCandidate(group: EstateReviewGroup, candidate: EstateReviewCandidate) {
  const keys = candidate.canApplyAll
    ? group.buildings.map((item) => item.key)
    : candidate.compatibleBuildingKeys;
  const method: EstateSelectionMethod = candidate.canApplyAll ? "batch-all" : "batch-compatible";
  for (const key of keys) {
    estateSelected.value[key] = candidate.id;
    estateSelectionMethods.value[key] = method;
  }
  message.success(
    candidate.canApplyAll
      ? `已为 ${keys.length} 个栋座一键匹配 ${candidate.outputName}`
      : `已匹配 ${keys.length} 个兼容栋座，冲突项仍需人工确认`,
  );
}

function manualBatchKeys(group: EstateReviewGroup, candidate: EstateReviewCandidate): string[] {
  if (candidate.districtConflict) return [];
  return group.buildings.filter((building) => building.candidateIds.includes(candidate.id)).map((building) => building.key);
}

function applyManualEstateCandidate(group: EstateReviewGroup, candidate: EstateReviewCandidate) {
  const keys = manualBatchKeys(group, candidate);
  for (const key of keys) {
    estateSelected.value[key] = candidate.id;
    estateSelectionMethods.value[key] = "batch-manual";
  }
  message.success(`已为 ${keys.length} 项选择 ${candidate.outputName}，下一步核对栋座规范化建议`);
}

function markEstateGroupUnmatched(group: EstateReviewGroup) {
  for (const building of group.buildings) {
    estateSelected.value[building.key] = UNMATCHED_ESTATE;
    delete estateSelectionMethods.value[building.key];
  }
  message.info(`已将 ${group.raw || "该小区"} 的 ${group.buildings.length} 个栋座设为暂不匹配`);
}

function unresolvedBuildings(): number {
  return estateReviews.value.reduce(
    (total, group) => total + group.buildings.filter((item) => !estateSelected.value[item.key]).length,
    0,
  );
}

async function confirmEstate() {
  const snapshot = currentEstateSnapshot();
  if (estateSnapshot.value === snapshot) {
    step.value = 5;
    return;
  }
  busy.value = true;
  try {
    const selected = Object.fromEntries(
      Object.entries(estateSelected.value).map(([key, value]) => [key, value === UNMATCHED_ESTATE ? "" : value]),
    );
    const result = await buildingReviewMutation.mutateAsync({ id: taskId.value, value: selected, methods: estateSelectionMethods.value });
    if (!workspaceAvailable()) return;
    loadBuildingReviews(result.reviews);
    estateSnapshot.value = snapshot;
    exportResult.value = null;
    roleDrafts.value = {};
    sessionStorage.setItem(REVIEW_TASK_KEY, taskId.value);
    step.value = 5;
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    message.error(errorMessage(error));
  } finally {
    busy.value = false;
  }
}

function loadBuildingReviews(reviews: BuildingReviewItem[]) {
  buildingReviews.value = reviews;
  buildingSelected.value = Object.fromEntries(reviews.map((item) => [item.key, item.confirmed ? item.selected : item.suggested || ""]));
  buildingKinds.value = Object.fromEntries(reviews.map((item) => [item.key, item.selectionKind || (item.allowCustom ? "custom" : "dictionary")]));
  buildingConfirmed.value = Object.fromEntries(reviews.map((item) => [item.key, item.confirmed]));
}

function changeBuildingKind(review: BuildingReviewItem, mode: string | number) {
  if (mode !== "custom" && mode !== "dictionary" && mode !== "unmatched") return;
  buildingKinds.value[review.key] = mode;
  buildingSelected.value[review.key] = mode === "custom" ? review.suggested : "";
  buildingConfirmed.value[review.key] = false;
}

function pendingBuildingCount() {
  return buildingReviews.value.filter((review) => !buildingConfirmed.value[review.key]).length;
}

function buildingIsSaved(review: BuildingReviewItem) {
  return review.confirmed && buildingConfirmed.value[review.key]
    && review.selectionKind === buildingKinds.value[review.key]
    && review.selected === buildingSelected.value[review.key]?.trim();
}

function buildingReviewStatus(review: BuildingReviewItem) {
  if (!buildingConfirmed.value[review.key]) return review.reason;
  if (!buildingIsSaved(review)) return "已核对，待保存";
  if (review.selectionKind === "custom") return "人工已确认（字典未覆盖）";
  return review.selectionKind === "unmatched" ? "已保存暂不匹配" : "字典候选已保存";
}

onMounted(async () => {
  if (sessionStorage.getItem(UPLOAD_TASK_KEY)) {
    await restoreUpload();
    return;
  }
  const savedId = sessionStorage.getItem(REVIEW_TASK_KEY);
  if (!savedId) {
    const mappingId = sessionStorage.getItem(MAPPING_TASK_KEY);
    if (mappingId) await restoreMapping(mappingId);
    return;
  }
  busy.value = true;
  try {
    const result = await api.savedBuildingReview(savedId);
    if (!workspaceAvailable()) return;
    taskId.value = savedId;
    kind.value = result.kind;
    activeKind.value = result.kind;
    const workflow = result.workflow;
    if (workflow) {
      sheets.value = workflow.sheets;
      originalName.value = workflow.originalName;
      sourceAvailable.value = workflow.sourceAvailable;
      if (workflow.sheetResult) {
        selectedSheetKey.value = JSON.stringify([workflow.sheet, workflow.headerRow]);
        targets.value = workflow.sheetResult.targets;
        suggestions.value = workflow.sheetResult.suggestions;
      }
      mapping.value = workflow.mapping;
      mappingSnapshot.value = recordSnapshot(mapping.value);
      estateReviews.value = workflow.estateReviews;
      estateSelected.value = Object.fromEntries(Object.entries(workflow.estateSelected).map(([key, value]) => [key, value || UNMATCHED_ESTATE]));
      estateSelectionMethods.value = Object.fromEntries(Object.entries(workflow.estateSelectionMethods).filter(([key]) => !!workflow.estateSelected[key]));
      estateSnapshot.value = currentEstateSnapshot();
    }
    entrustDate.value = new Date(`${result.entrustDate}T12:00:00`).getTime();
    loadBuildingReviews(result.reviews);
    unitRulesEnabled.value = !!result.unitRulesEnabled;
    legacyRoleFlow.value = typeof result.manualReviewComplete !== "boolean";
    exportResult.value = result.roleExport ?? result.lastExport ?? null;
    roleMode.value = result.roleExport ? "complete" : result.lastExport ? "original" : savedRoleMode(savedId);
    step.value = exportResult.value ? 7 : result.manualReviewComplete
      ? (unitRulesEnabled.value && !result.unitAnalysisReady ? 6 : stepAfterCleaning(legacyRoleFlow.value, roleMode.value))
      : 5;
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    sessionStorage.removeItem(REVIEW_TASK_KEY);
    const mappingId = sessionStorage.getItem(MAPPING_TASK_KEY);
    if (mappingId) await restoreMapping(mappingId);
    else message.warning(errorMessage(error));
  } finally {
    busy.value = false;
  }
});

async function restoreUpload() {
  if (busy.value) return;
  let saved: { id: string; kind: BatchKind; name: string; unitRulesEnabled?: boolean };
  try {
    saved = JSON.parse(sessionStorage.getItem(UPLOAD_TASK_KEY) || "null");
    if (!saved?.id || !["sale", "rent"].includes(saved.kind) || !saved.name) throw new Error("invalid upload context");
  } catch {
    sessionStorage.removeItem(UPLOAD_TASK_KEY);
    uploadCanResume.value = false;
    return;
  }
  taskId.value = saved.id;
  kind.value = saved.kind;
  activeKind.value = saved.kind;
  unitRulesEnabled.value = !!saved.unitRulesEnabled;
  step.value = 2;
  uploadError.value = "";
  uploadCanResume.value = true;
  busy.value = true;
  uploadStage.value = "正在恢复上传进度";
  uploadController = new AbortController();
  try {
    const result = await pollUpload(saved.id, (stage) => { uploadStage.value = stage; }, uploadController.signal, saved.name);
    if (!workspaceAvailable()) return;
    clearReviews();
    sessionStorage.removeItem(MAPPING_TASK_KEY);
    sheets.value = result.sheets;
    originalName.value = result.received.name;
    sourceAvailable.value = true;
    message.success("已恢复上传结果，请选择工作表");
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    if (!uploadController.signal.aborted) {
      uploadError.value = errorMessage(error);
      message.warning(uploadError.value);
    }
  } finally {
    busy.value = false;
    uploadStage.value = "";
  }
}

async function restoreMapping(savedId: string) {
  busy.value = true;
  mappingStage.value = "正在恢复楼盘检查";
  mappingController = new AbortController();
  try {
    const status = await recoverMappingStatus(savedId, (stage) => { mappingStage.value = stage; }, mappingController.signal);
    if (!workspaceAvailable()) return;
    const workflow = status.workflow;
    if (!workflow?.sheetResult) {
      sessionStorage.removeItem(MAPPING_TASK_KEY);
      throw new Error("未找到可恢复的楼盘检查，请重新选择工作表");
    }
    taskId.value = savedId;
    kind.value = workflow.kind;
    activeKind.value = workflow.kind;
    unitRulesEnabled.value = !!workflow.unitRulesEnabled;
    sheets.value = workflow.sheets;
    originalName.value = workflow.originalName;
    sourceAvailable.value = workflow.sourceAvailable;
    selectedSheetKey.value = JSON.stringify([workflow.sheet, workflow.headerRow]);
    targets.value = workflow.sheetResult.targets;
    suggestions.value = workflow.sheetResult.suggestions;
    mapping.value = workflow.mapping;
    entrustDate.value = new Date(`${workflow.entrustDate}T12:00:00`).getTime();
    step.value = 3;
    const result = await waitForMapping(savedId, status, (stage) => { mappingStage.value = stage; }, mappingController.signal, workflow.mapping);
    if (!workspaceAvailable()) return;
    if (result.errors.length) throw new Error(String(result.errors[0].type || "请检查字段映射"));
    clearReviews();
    mappingSnapshot.value = recordSnapshot(mapping.value);
    estateReviews.value = result.reviews;
    step.value = 4;
    message.success("已恢复楼盘检查结果");
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    if (!mappingController.signal.aborted) {
      mappingError.value = errorMessage(error);
      message.warning(mappingError.value);
    }
  } finally {
    busy.value = false;
    mappingStage.value = "";
  }
}

async function confirmBuilding() {
  if (pendingBuildingCount()) {
    message.warning("请逐项确认栋座，或选择暂不匹配后确认");
    return;
  }
  busy.value = true;
  try {
    await buildingConfirmMutation.mutateAsync({
      id: taskId.value,
      value: buildingSelected.value,
      date: new Date(entrustDate.value).toISOString().slice(0, 10),
      kinds: buildingKinds.value,
    });
    if (!workspaceAvailable()) return;
    const saved = await api.savedBuildingReview(taskId.value);
    if (!workspaceAvailable()) return;
    loadBuildingReviews(saved.reviews);
    legacyRoleFlow.value = typeof saved.manualReviewComplete !== "boolean";
    exportResult.value = null;
    roleDrafts.value = {};
    unitSummary.value = null;
    roleMode.value = null;
    sessionStorage.removeItem(ROLE_MODE_KEY);
    step.value = unitRulesEnabled.value ? 6 : stepAfterCleaning(legacyRoleFlow.value, roleMode.value);
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    message.error(errorMessage(error));
  } finally {
    busy.value = false;
  }
}

async function exportFile(cleanOnly: boolean) {
  busy.value = true;
  try {
    exportResult.value = await exportByRoleMode(taskId.value, cleanOnly,
      legacyRoleFlow.value ? "original" : roleMode.value || "original",
      { baseline: api.export, roles: personnel.roles, completed: personnel.exportRoles }, getRoleExportKey);
    if (!workspaceAvailable()) return;
    sourceAvailable.value = false;
    message.success("文件已生成");
    if (!cleanOnly) showCompletionModal.value = true;
    await queryClient.invalidateQueries({ queryKey: ["reports"] });
  } catch (error: unknown) {
    if (!workspaceAvailable()) return;
    message.error(errorMessage(error));
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="mb-8 flex items-center justify-between">
    <div>
      <div class="text-sm font-semibold uppercase tracking-widest text-tsinghua">数据清洗</div>
      <h1 class="mt-2 text-3xl font-bold text-slate-800">房源数据清洗</h1>
      <p class="mt-2 text-slate-500">从原始文件到标准导入文件，逐步确认每一个关键结果。</p>
    </div>
    <n-tag v-if="taskId" type="info" round>任务 {{ taskId }}</n-tag>
  </div>

  <MemoryStatus v-if="taskId && [4,5,6,7,9,10].includes(step)" :key="`${taskId}:${step}`" :task-id="taskId" />
  <n-spin :show="busy" :description="mappingStage || uploadStage || undefined">
    <div v-if="step !== 8" class="mb-4"><n-button :disabled="busy || step === 1 || !!exportResult" @click="goBack">返回上一步</n-button></div>
    <n-card v-if="step === 1" title="创建清洗批次" class="shadow-sm">
      <p class="mb-5 text-slate-500">请选择本次数据对应的业务类型。</p>
      <n-space>
        <n-button :type="kind === 'sale' ? 'primary' : 'default'" size="large" @click="kind = 'sale'">出售房源</n-button>
        <n-button :type="kind === 'rent' ? 'primary' : 'default'" size="large" @click="kind = 'rent'">出租房源</n-button>
      </n-space>
      <MemorySource v-if="kind === 'sale'" v-model:enabled="memoryEnabled" v-model:group="memoryGroup" />
      <div class="mt-6 flex justify-end"><n-button type="primary" :disabled="!kind" @click="createTask">{{ taskId && kind === activeKind ? '继续当前任务' : '创建任务并上传文件' }}</n-button></div>
    </n-card>

    <n-card v-else-if="step === 2" title="上传原始文件" class="shadow-sm">
      <input type="file" accept=".csv,.xls,.xlsx" :disabled="busy" class="mb-5 block w-full rounded border border-dashed border-slate-300 bg-white p-8" @change="handleFileChange" />
      <n-alert v-if="uploadError" type="error" class="mb-5">{{ uploadError }}</n-alert>
      <n-button v-if="uploadError && uploadCanResume" :disabled="busy" class="mb-5" @click="restoreUpload">恢复上传进度（不重传文件）</n-button>
      <p v-if="originalName" class="mb-4">已上传：{{ originalName }}</p>
      <n-alert v-if="originalName && !sourceAvailable" class="mb-4">源文件已在导出后清理。当前工作表可继续使用；如需改选其他工作表，请重新上传文件。</n-alert>
      <n-alert v-if="sheets.length" type="success" title="文件识别完成" class="mb-4">请选择要清洗的工作表。</n-alert>
      <div v-for="sheet in sheets" :key="sheet.name" class="mb-3 flex items-center justify-between rounded-lg border bg-white p-4">
        <div>
          <div class="font-medium">{{ sheet.name }}</div>
          <div class="text-sm text-slate-500">{{ sheet.rows == null ? '记录数将在选择后统计' : `${sheet.rows} 条记录` }} · {{ sheet.previewLimited ? '预览 ' : '' }}{{ sheet.cols }} 列 · 表头第 {{ sheet.headerRow }} 行</div>
        </div>
        <n-button type="primary" secondary @click="selectSheet(sheet)">选择工作表</n-button>
      </div>
    </n-card>

    <n-card v-else-if="step === 3" title="确认字段映射" class="shadow-sm">
      <n-alert v-if="mappingError" type="error" class="mb-4">{{ mappingError }}</n-alert>
      <n-alert v-if="mappingStage" type="info" class="mb-4">{{ mappingStage }}。检查在后台继续，短暂断网后会自动恢复查询。</n-alert>
      <div class="overflow-x-auto">
        <table class="w-full text-left text-sm">
          <thead><tr class="border-b text-slate-500"><th class="p-3">原始字段</th><th class="p-3">目标字段</th><th class="p-3">置信度</th><th class="p-3">判断依据</th></tr></thead>
          <tbody>
            <tr v-for="item in suggestions" :key="item.source" class="border-b">
              <td class="p-3 font-medium">{{ item.source }}</td>
              <td class="p-3"><n-select v-model:value="mapping[item.source]" :disabled="busy" :options="[{ label: '不导入', value: '__ignore__' }, ...targets.map((target) => ({ label: target, value: target }))]" /></td>
              <td class="p-3">{{ Math.round(item.confidence * 100) }}%</td>
              <td class="p-3 text-slate-500">{{ item.reason }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="mt-6 flex justify-end">
        <n-button type="primary" :loading="busy" :disabled="busy" @click="confirmMapping">确认映射 检查楼盘</n-button>
      </div>
    </n-card>

    <n-card v-else-if="step === 4" title="楼盘审核" class="shadow-sm">
      <n-alert class="mb-4" :type="estateReviews.length ? 'info' : 'success'">
        {{ estateReviews.length ? "同一原始小区已合并展示。确认楼盘与期名后，可批量选择此楼盘（含未覆盖栋座）；下一步会展示栋座规范化建议，供核对和手动修改。" : "小区与期名已全部自动确认，无需人工复核。" }}
      </n-alert>
      <div v-if="estateReviews.length" class="mb-4 flex flex-wrap items-center justify-between gap-3">
        <n-input v-model:value="estateFilter" clearable placeholder="按原始小区名称查找" aria-label="查找待审核小区" class="max-w-sm" />
        <span class="text-sm text-slate-500">共 {{ filteredEstateReviews.length }} 组小区，每页 {{ estatePageSize }} 组；翻页和搜索会保留已选结果。</span>
        <n-pagination v-model:page="estatePage" :page-size="estatePageSize" :item-count="filteredEstateReviews.length" show-quick-jumper />
      </div>
      <n-collapse v-if="visibleEstateReviews.length" :key="`${estatePage}:${estateFilter}`" :default-expanded-names="visibleEstateReviews.map((group) => group.key)">
        <n-collapse-item v-for="group in visibleEstateReviews" :key="group.key" :name="group.key">
          <template #header>
            <div class="min-w-0 py-2">
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-semibold text-slate-800">{{ group.raw || "小区名称为空" }}</span>
                <n-tag size="small" :bordered="false">影响 {{ group.rows.length }} 行</n-tag>
                <n-tag size="small" type="info" :bordered="false">{{ group.buildingCount }} 个栋座</n-tag>
                <n-tag v-if="group.buildings.some((item) => !estateSelected[item.key])" size="small" type="warning" :bordered="false">
                  待确认 {{ group.buildings.filter((item) => !estateSelected[item.key]).length }} 项
                </n-tag>
              </div>
              <div class="mt-1 truncate text-xs text-slate-500">栋座：{{ groupBuildingSummary(group) }}<span v-if="group.sourceDistricts?.length"> · 原表行政区：{{ group.sourceDistricts.join("、") }}</span></div>
            </div>
          </template>

          <div class="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg bg-amber-50 px-4 py-3">
            <span class="text-sm text-amber-800">无法确认标准楼盘时，可暂不匹配并在导出结果中保留阻断异常。</span>
            <n-button size="small" type="warning" secondary @click="markEstateGroupUnmatched(group)">全部暂不匹配</n-button>
          </div>

          <EstateDictionarySearch :key="`${taskId}:${group.key}`" :task-id="taskId" :group="group" @candidate-added="updateEstateGroup" />

          <div class="mb-4 grid gap-3 xl:grid-cols-2">
            <div v-for="candidate in group.candidates" :key="candidate.id" class="rounded-lg border border-slate-200 bg-slate-50 p-4">
              <div class="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <div class="font-semibold text-slate-800">{{ candidate.outputName }}</div>
                  <div class="mt-1 text-xs text-slate-500">{{ candidate.district }} · {{ candidate.businessArea }}</div>
                </div>
                <n-button
                  v-if="candidate.canApplyAll || candidate.canApplyCompatible"
                  size="small"
                  :type="candidate.canApplyAll ? 'primary' : 'default'"
                  :disabled="!candidate.canApplyAll && !candidate.canApplyCompatible"
                  @click="applyEstateCandidate(group, candidate)"
                >
                  {{ candidate.canApplyAll ? "一键匹配全部" : candidate.canApplyCompatible ? "匹配兼容栋座" : "无可批量栋座" }}
                </n-button>
                <n-button size="small" type="primary" secondary :disabled="!manualBatchKeys(group, candidate).length" @click="applyManualEstateCandidate(group, candidate)">批量选择此楼盘（含未覆盖）</n-button>
              </div>
              <div class="mt-3 flex flex-wrap gap-2 text-xs">
                <n-tag size="small" type="info" :bordered="false">覆盖 {{ candidate.coverageCount }}/{{ group.buildingCount }}</n-tag>
                <n-tag size="small" type="success" :bordered="false">唯一 {{ candidate.uniqueCoverageCount }}</n-tag>
                <n-tag v-if="candidate.districtConflict" size="small" type="warning" :bordered="false">与原表行政区不同</n-tag>
                <n-tag v-if="candidate.conflictCount" size="small" type="warning" :bordered="false">冲突 {{ candidate.conflictCount }}</n-tag>
                <n-tag v-if="candidate.unknownBuildingKeys.length" size="small" :bordered="false">缺少期名依据 {{ candidate.unknownBuildingKeys.length }}</n-tag>
              </div>
              <p v-if="candidate.coverageCount < group.buildingCount" class="mt-2 text-xs text-amber-700">部分栋座未获字典确认。核对楼盘与期名后可人工选择，下一步继续核对栋座。</p>
            </div>
          </div>

          <div class="overflow-x-auto rounded-lg border border-slate-200">
            <table class="w-full min-w-[760px] text-left text-sm">
              <thead>
                <tr class="bg-slate-50 text-slate-500">
                  <th class="p-3">原始栋座</th>
                  <th class="p-3">影响行数</th>
                  <th class="p-3">标准小区与期名</th>
                  <th class="p-3">匹配状态</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="building in group.buildings" :key="building.key" class="border-t border-slate-100">
                  <td class="p-3 font-medium text-slate-800">{{ building.rawBuilding || "栋座为空" }}</td>
                  <td class="p-3 text-slate-500">{{ building.rows.length }} 行</td>
                  <td class="p-3">
                    <n-select
                      clearable
                      filterable
                      :value="estateSelected[building.key] || null"
                      :options="candidateOptions(group, building)"
                      placeholder="请选择标准小区"
                      @update:value="(value) => updateEstateSelection(building.key, value)"
                    />
                  </td>
                  <td class="p-3">
                    <n-tag :type="buildingStatus(group, building).type" :bordered="false">
                      {{ buildingStatus(group, building).label }}
                    </n-tag>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </n-collapse-item>
      </n-collapse>
      <p v-if="estateReviews.length && !filteredEstateReviews.length" class="my-6 text-slate-500">没有找到符合名称的小区，请修改搜索条件。</p>
      <div v-if="filteredEstateReviews.length > estatePageSize" class="mt-5 flex justify-end">
        <n-pagination v-model:page="estatePage" :page-size="estatePageSize" :item-count="filteredEstateReviews.length" show-quick-jumper />
      </div>
      <div class="mt-6 flex flex-wrap items-center justify-end gap-3">
        <span v-if="unresolvedBuildings()" class="text-sm text-amber-700">仍有 {{ unresolvedBuildings() }} 个栋座未确认，可暂不匹配并在导出时保留阻断异常。</span>
        <n-button type="primary" @click="confirmEstate">保存确认并检查栋座</n-button>
      </div>
    </n-card>

    <n-card v-else-if="step === 5" title="栋座审核" class="shadow-sm">
      <n-alert class="mb-4">未覆盖栋座优先参考同楼盘同一期名已有栋座的写法，请核对或手动修改后确认。人工填写不代表字典已覆盖该栋座。</n-alert>
      <p v-if="!buildingReviews.length" class="mb-4 text-slate-500">栋座已全部自动确认，无需人工复核。</p>
      <div v-for="(review, index) in buildingReviews" :key="review.key || index" class="mb-4 rounded-lg border p-4">
        <div class="mb-3 font-medium">{{ review.estate }} · 影响 {{ review.rows.length }} 行</div>
        <p class="mb-3 text-sm">原始栋座：{{ review.raw || "（为空）" }}</p>
        <n-tag class="mb-3" :type="buildingConfirmed[review.key] ? 'success' : 'warning'" :bordered="false">
          {{ buildingReviewStatus(review) }}
        </n-tag>
        <n-radio-group :value="buildingKinds[review.key]" @update:value="changeBuildingKind(review, $event)">
          <n-space>
            <n-radio v-if="review.allowCustom" value="custom">规范化 / 人工填写</n-radio>
            <n-radio v-if="review.candidates.length" value="dictionary">选择字典候选</n-radio>
            <n-radio value="unmatched">暂不匹配</n-radio>
          </n-space>
        </n-radio-group>
        <div v-if="buildingKinds[review.key] === 'custom'" class="mt-3 max-w-xl">
          <p class="mb-2 text-sm text-slate-500">规范化建议：{{ review.suggested || '无法明确识别，请手动填写或暂不匹配' }}</p>
          <p v-if="review.suggestionBasis" class="mb-2 text-sm text-slate-500">建议依据：{{ review.suggestionBasis }}</p>
          <n-input v-model:value="buildingSelected[review.key]" :maxlength="100" :aria-label="`${review.estate} ${review.raw || '空栋座'} 最终栋座`" placeholder="填写最终栋座，可按实际情况修改" @update:value="buildingConfirmed[review.key] = false" />
        </div>
        <n-select v-else-if="buildingKinds[review.key] === 'dictionary'" v-model:value="buildingSelected[review.key]" class="mt-3 max-w-xl" :options="review.candidates.map((value) => ({ label: value, value }))" placeholder="请选择栋座候选" @update:value="buildingConfirmed[review.key] = false" />
        <p class="mt-3 text-sm">最终栋座：{{ buildingKinds[review.key] === 'unmatched' ? '保留原值，并记录阻断异常' : buildingSelected[review.key] || '待填写' }}</p>
        <n-button class="mt-3" size="small" :disabled="buildingConfirmed[review.key] || (buildingKinds[review.key] !== 'unmatched' && !buildingSelected[review.key]?.trim())" @click="buildingConfirmed[review.key] = true">{{ buildingIsSaved(review) ? '已保存' : buildingConfirmed[review.key] ? '已核对，保存后生效' : '确认此栋座' }}</n-button>
      </div>
      <div class="mb-5 max-w-xs">
        <div class="mb-2 text-sm text-slate-500">统一委托日期</div>
        <n-date-picker v-model:value="entrustDate" type="date" />
      </div>
      <div class="mt-6 flex items-center justify-end gap-3">
        <n-button @click="buildingReviews.forEach(review => { if (buildingSelected[review.key]?.trim() && buildingKinds[review.key] !== 'unmatched') buildingConfirmed[review.key] = true; })">已核对，批量确认已填写栋座</n-button>
        <span class="text-sm text-slate-500">{{ pendingBuildingCount() }} 项待确认</span>
        <n-button type="primary" :disabled="!!pendingBuildingCount()" @click="confirmBuilding">保存审核并继续</n-button>
      </div>
    </n-card>

    <n-card v-else-if="step === 9" title="是否完善角色人信息" class="shadow-sm">
      <p class="mb-5 text-slate-600">楼盘、栋座和单元清洗已完成。请选择本次是否需要匹配人员花名册。</p>
      <n-button v-if="unitRulesEnabled" class="mb-5" @click="openUnitReview">人工复核单元并保存确认记忆</n-button>
      <div class="grid gap-4 lg:grid-cols-2">
        <section class="rounded-lg border border-slate-200 p-5">
          <h2 class="mb-2 text-lg font-semibold">不完善角色人，直接导出</h2>
          <p class="mb-5 text-sm text-slate-500">保留原有角色人姓名、工号、部门和部门代码，不应用花名册匹配或人员替换。未分配人员不会阻止导出。</p>
          <n-button type="primary" :disabled="busy" @click="chooseRoleMode('original')">保留原角色信息并进入导出</n-button>
        </section>
        <section class="rounded-lg border border-slate-200 p-5">
          <h2 class="mb-2 text-lg font-semibold">完善角色人后导出</h2>
          <p class="mb-5 text-sm text-slate-500">按花名册补齐工号、部门和部门代码。花名册中找不到的人员需先分配，也可以随后选择跳过。</p>
          <n-button :disabled="busy" @click="chooseRoleMode('complete')">进入角色人信息完善</n-button>
        </section>
      </div>
    </n-card>
    <RoleReview v-else-if="step === 8" :key="taskId" :task-id="taskId" :drafts="roleDrafts" @done="step = 7" @skip="chooseRoleMode('original')" @back="step = 5" @busy="busy = $event" />
    <UnitReview v-else-if="step === 10 && unitRulesEnabled" :key="taskId" :task-id="taskId" @blocked="value => unitBlocked = value" @complete="summary => { unitSummary = summary; step = stepAfterCleaning(legacyRoleFlow, roleMode); }" @refresh="unitSummary = null; restoreMapping(taskId)" />
    <UnitAnalysis v-else-if="step === 6 && unitRulesEnabled" :key="taskId" :task-id="taskId" @blocked="value => unitBlocked = value" @complete="summary => { unitSummary = summary; step = stepAfterCleaning(legacyRoleFlow, roleMode); }" />

    <n-card v-else title="导出结果" class="shadow-sm">
      <n-result v-if="!exportResult" status="info" title="复核流程已完成" :description="legacyRoleFlow || roleMode !== 'complete' ? '本次不完善角色人信息。导出保留楼盘、栋座和单元清洗结果，以及原有角色人资料。' : '人工审核和角色匹配已完成，请选择导出方式；缺失部门代码等问题保留为异常'" />
      <n-alert v-if="unitSummary && !exportResult" class="mb-4">单元自动处理：通过 {{ unitSummary.auto }} 行，人工核实 {{ unitSummary.manual }} 行，保留异常 {{ unitSummary.unverified }} 行，无需逐项确认。</n-alert>
      <div v-if="exportResult" class="mb-5 rounded-lg bg-emerald-50 p-4 text-emerald-800">
        已生成 {{ exportResult.report?.最终输出记录数 }} 条记录，阻断异常 {{ exportResult.report?.阻断异常数量 }} 条。
      </div>
      <div class="flex justify-end">
        <n-space v-if="!exportResult">
          <n-button v-if="unitRulesEnabled" @click="openUnitReview">人工复核单元并保存确认记忆</n-button>
          <n-button v-if="!legacyRoleFlow" @click="step = 9">重新选择是否完善角色人</n-button>
          <n-button type="primary" @click="exportFile(false)">导出全部数据</n-button>
          <n-button secondary @click="exportFile(true)">仅导出无阻断异常</n-button>
        </n-space>
        <n-space v-else>
          <n-button type="primary" tag="a" :href="exportResult.downloadUrl || exportResult.ossUrl || '/download/' + exportResult.downloadId" target="_blank">下载文件</n-button>
          <n-button v-if="exportResult.roleDownloadUrl" secondary tag="a" :href="exportResult.roleDownloadUrl" target="_blank">下载角色核对表</n-button>
          <n-button v-if="exportResult.downloadUrl?.match(/reports\/(\d+)\/download/)" secondary tag="a" :href="'/phone-detection?reportId=' + exportResult.downloadUrl.match(/reports\/(\d+)\/download/)?.[1]">检测业主号码</n-button>
          <n-button secondary @click="startNewTask">开始新任务</n-button>
        </n-space>
      </div>
    </n-card>
  </n-spin>
  <n-modal v-if="route.path === '/'" v-model:show="showCompletionModal" preset="card" title="任务完成" class="!w-[min(480px,95vw)]" :mask-closable="false">
    <p>全部数据已生成，可下载本次文件，也可稍后到“历史报告”中下载。</p>
    <template #footer>
      <n-space justify="end">
        <n-button @click="showCompletionModal = false">关闭</n-button>
        <n-button v-if="exportResult" tag="a" :href="exportResult.downloadUrl || exportResult.ossUrl || '/download/' + exportResult.downloadId" target="_blank">下载文件</n-button>
        <n-button type="primary" @click="startNewTask">开启新任务</n-button>
      </n-space>
    </template>
  </n-modal>
</template>
