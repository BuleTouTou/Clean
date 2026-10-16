<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from "vue";
import { useQuery } from "@tanstack/vue-query";
import { NAlert, NButton, NCard, NCheckbox, NEmpty, NInput, NPagination, NSelect, NSpin, NTag, useMessage } from "naive-ui";
import { api, DictionaryRequestError, type DictionaryRecord, type DictionaryAliasConflict, type DictionaryImportConflict, type DictionaryImportPreview, type DictionaryResolution, type DictionarySourceVersion } from "../../api";
import { authState } from "../../auth";
import DictionaryBuildingCards from "../../components/DictionaryBuildingCards.vue";
import { actorName, aliasConflictKeys, detailText, dictionaryTime, dictionaryListQueryPolicy, splitAliases, unitText } from "../../dictionary";

interface AliasDraft {
  record: DictionaryRecord; revision: number; aliases: string; overrideEnabled: boolean; override: string;
  saving: boolean; error: string; latest?: DictionaryRecord; conflicts: DictionaryAliasConflict[];
}
const message = useMessage();
const isAdmin = computed(() => authState.user?.role === "admin");
const searchInput = ref("");
const keyword = ref("");
const district = ref<string | null>(null);
const businessArea = ref<string | null>(null);
const phase = ref<string | null>(null);
const includeInactive = ref(false);
const page = ref(1);
const pageSize = ref(5);
const drafts = reactive<Record<string, AliasDraft>>({});
const expanded = reactive<Record<string, boolean>>({});
const buildingsExpanded = reactive<Record<string, boolean>>({});
const unassociatedExpanded = ref(false);
const dictionaryScroll = ref<HTMLElement>();
const details = reactive<Record<string, DictionaryRecord>>({});
const detailLoading = reactive<Record<string, boolean>>({});
const detailErrors = reactive<Record<string, string>>({});
const undoStates = reactive<Record<string, { eventId: string; revision: number; loading: boolean; conflicts: DictionaryAliasConflict[]; error: string }>>({});
const dictionaryQuery = useQuery({
  queryKey: computed(() => ["estate-dictionary", keyword.value, district.value, businessArea.value, phase.value, includeInactive.value, page.value, pageSize.value]),
  queryFn: ({ signal }) => api.dictionary({ q: keyword.value, district: district.value ?? undefined, businessArea: businessArea.value ?? undefined, phase: phase.value ?? undefined, includeInactive: includeInactive.value, page: page.value, pageSize: pageSize.value }, signal),
  ...dictionaryListQueryPolicy,
});
const groups = computed(() => dictionaryQuery.data.value?.items ?? []);
const filterOptions = (values?: string[]) => (values ?? []).map(value => ({ label: value || "未提供", value }));
const draftCount = computed(() => Object.keys(drafts).length);
const counts = computed(() => dictionaryQuery.data.value?.filteredCounts);
const errorText = (error: unknown) => error instanceof Error ? error.message : "操作失败，请重试";

async function revealPanel(event: Event) {
  const button = event.currentTarget as HTMLElement | null;
  const section = button?.closest("tbody");
  await nextTick();
  if (dictionaryScroll.value) dictionaryScroll.value.scrollLeft = 0;
  section?.querySelector(".dictionary-cards-row")?.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "smooth" });
}
async function toggleBuildings(id: string, event: Event) {
  buildingsExpanded[id] = !buildingsExpanded[id];
  if (buildingsExpanded[id]) await revealPanel(event);
}
async function toggleUnassociated(event: Event) {
  unassociatedExpanded.value = !unassociatedExpanded.value;
  if (unassociatedExpanded.value) await revealPanel(event);
}

async function search(all = false) {
  if (all) { searchInput.value = ""; district.value = null; businessArea.value = null; phase.value = null; }
  keyword.value = all ? "" : searchInput.value.trim(); page.value = 1;
  await nextTick();
  if (!dictionaryQuery.isFetching.value) void dictionaryQuery.refetch();
}
function updateFilter(kind: "district" | "businessArea" | "phase", value: string | null) {
  ({ district, businessArea, phase })[kind].value = value; page.value = 1;
}
function startEdit(record: DictionaryRecord) {
  if (drafts[record.id]) return;
  drafts[record.id] = { record, revision: record.revision, aliases: record.extraAliases.join("\n"), overrideEnabled: record.sourceOverride !== null,
    override: record.sourceOverride ?? "", saving: false, error: "", conflicts: [] };
}
function currentRecord(record: DictionaryRecord) {
  const detail = details[record.id];
  return detail && detail.revision === record.revision && detail.dictionaryVersion === dictionaryQuery.data.value?.dictionaryVersion ? detail : record;
}
watch(() => dictionaryQuery.data.value?.dictionaryVersion, async (version, previous) => {
  Object.keys(details).forEach(id => { if (details[id].dictionaryVersion !== dictionaryQuery.data.value?.dictionaryVersion) delete details[id]; });
  if (version === undefined || previous === undefined || version === previous) return;
  await Promise.all(groups.value.flatMap(group => group.records).filter(record => expanded[record.id]).map(async record => {
    detailLoading[record.id] = true; delete detailErrors[record.id];
    try { details[record.id] = await api.dictionaryRecord(record.id); }
    catch (error) { detailErrors[record.id] = errorText(error); }
    finally { detailLoading[record.id] = false; }
  }));
});
async function saveAliases(id: string, acknowledge = false) {
  const draft = drafts[id]; if (!draft || draft.saving || draft.latest) return;
  draft.saving = true; draft.error = "";
  try {
    const record = await api.saveDictionaryAliases(id, { revision: draft.revision, extraAliases: splitAliases(draft.aliases),
      sourceOverride: draft.overrideEnabled ? splitAliases(draft.override).join("、") : null,
      ...(acknowledge ? { acknowledgedConflicts: aliasConflictKeys(draft.conflicts) } : {}) });
    // Re-read after a successful write rather than trusting the local editor values.
    const saved = await api.dictionaryRecord(record.id ?? id);
    details[id] = saved; delete drafts[id];
    await dictionaryQuery.refetch();
    if (isAdmin.value && showVersions.value) await loadVersions();
    message.success("别名已保存并回读，新的楼盘检查立即使用更新后的字典");
  } catch (error) {
    draft.error = errorText(error);
    if (error instanceof DictionaryRequestError) {
      if (error.detail.latest) draft.latest = error.detail.latest;
      if (error.detail.conflicts) draft.conflicts = error.detail.conflicts;
    }
  } finally { draft.saving = false; }
}
function rebaseDraft(id: string) {
  const draft = drafts[id]; if (!draft?.latest) return;
  draft.record = draft.latest; draft.revision = draft.latest.revision; details[id] = draft.latest;
  draft.latest = undefined; draft.conflicts = []; draft.error = "已保留你的草稿，请核对后重新保存。";
}
async function toggleDetails(record: DictionaryRecord) {
  expanded[record.id] = !expanded[record.id];
  if (!expanded[record.id]) return;
  detailLoading[record.id] = true; delete detailErrors[record.id];
  try { details[record.id] = await api.dictionaryRecord(record.id); }
  catch (error) { detailErrors[record.id] = errorText(error); }
  finally { detailLoading[record.id] = false; }
}
function conflictLabel(conflict: DictionaryAliasConflict) {
  const related = conflict.related?.map(item => [item.name, item.phase, item.district, item.businessArea].filter(Boolean).join(" · ")).join("；");
  return [conflict.alias, conflict.message, related || [conflict.name, conflict.phase, conflict.district].filter(Boolean).join(" · ")].filter(Boolean).join("：") || detailText(conflict);
}
async function undoChange(record: DictionaryRecord, eventId: string, acknowledge = false) {
  if (drafts[record.id] || undoStates[record.id]?.loading) return;
  const state = acknowledge ? undoStates[record.id] : { eventId, revision: currentRecord(record).revision, loading: false, conflicts: [], error: "" };
  if (!state) return;
  undoStates[record.id] = state; state.loading = true; state.error = "";
  try {
    await api.undoDictionaryAliasChange(record.id, state.eventId, state.revision, acknowledge ? aliasConflictKeys(state.conflicts) : []);
    details[record.id] = await api.dictionaryRecord(record.id); await dictionaryQuery.refetch(); delete undoStates[record.id];
    if (isAdmin.value && showVersions.value) await loadVersions();
    message.success("此条别名修改已撤销，后续新增的其他补充别名继续保留");
  } catch (error) {
    state.error = errorText(error);
    if (error instanceof DictionaryRequestError) {
      state.conflicts = error.detail.conflicts ?? [];
      if (error.detail.latest) {
        state.error += "。已有人更新别名，请重新查看修改记录后选择撤销。";
        expanded[record.id] = true; await dictionaryQuery.refetch();
        try { details[record.id] = await api.dictionaryRecord(record.id); } catch { /* Keep the original conflict visible. */ }
      }
    }
  } finally { state.loading = false; }
}

const showImport = ref(false);
const showVersions = ref(false);
const estateFile = ref<File>();
const unitFile = ref<File>();
const useCurrentEstate = ref(false);
const useCurrentUnit = ref(false);
const importLoading = ref(false);
const publishing = ref(false);
const importError = ref("");
const preview = ref<DictionaryImportPreview>();
const previewSource = ref<{ kind: "import" } | { kind: "restore"; id: number }>({ kind: "import" });
const resolutions = reactive<Record<string, DictionaryResolution>>({});
const identitySearch = reactive<Record<string, string>>({});
const identityOptions = reactive<Record<string, Array<{ label: string; value: string }>>>({});
const identityLoading = reactive<Record<string, boolean>>({});
const versions = ref<DictionarySourceVersion[]>([]);
const versionsLoading = ref(false);
const versionsError = ref("");
const canPreview = computed(() => (!!estateFile.value || !!unitFile.value) && (!!estateFile.value || useCurrentEstate.value) && (!!unitFile.value || useCurrentUnit.value));
const unresolved = computed(() => preview.value?.conflicts.filter(conflict => {
  const resolution = resolutions[conflict.id];
  return !resolution || (resolution.action === "map" && !resolution.estateId) || (resolution.action === "manual" && resolution.value === undefined);
}).length ?? 0);
const summaryLabels: Record<string, string> = { added: "新增", modified: "修改", changed: "修改", deactivated: "拟停用", removed: "拟停用", unchanged: "未变化", retainedAliases: "保留补充别名", preservedAliases: "保留补充别名", extraAliasesRetained: "保留补充别名", conflicts: "待处理冲突", identityConflicts: "身份待核对", aliasConflicts: "别名冲突", sourceConflicts: "来源修正冲突", unassociated: "关联待核对", unassociatedGroups: "未关联小区组", sourceCleared: "来源别名清空" };
const conflictTypeLabels: Record<string, string> = { identity: "楼盘身份核对", duplicate_identity: "重复身份核对", source_override: "来源修正冲突", deactivation: "拟停用核对", ambiguity: "共享名称核对", unit_relation: "栋座单元关联核对" };
const actionLabels: Record<string, string> = { initialize: "首次入库", aliases: "别名修改", alias_edit: "别名修改", edit_aliases: "别名修改", undo: "撤销别名修改", import: "导入来源", restore: "恢复来源" };
function selectFile(kind: "estate" | "unit", event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0];
  if (kind === "estate") { estateFile.value = file; if (file) useCurrentEstate.value = false; }
  else { unitFile.value = file; if (file) useCurrentUnit.value = false; }
  preview.value = undefined; importError.value = "";
}
async function makePreview(source = previewSource.value) {
  importLoading.value = true; importError.value = "";
  try {
    const next = source.kind === "restore" ? await api.restoreDictionaryPreview(source.id) : await api.dictionaryImportPreview({ estateFile: estateFile.value, unitFile: unitFile.value, useCurrentEstate: useCurrentEstate.value, useCurrentUnit: useCurrentUnit.value });
    // A regenerated preview may reflect new user changes; require fresh decisions.
    Object.keys(resolutions).forEach(key => delete resolutions[key]);
    next.conflicts.forEach(conflict => {
      if (conflict.incomingFields) identitySearch[conflict.id] = String(conflict.incomingFields["小区"] || conflict.incomingFields["楼盘"] || "");
      if (Array.isArray(conflict.related)) identityOptions[conflict.id] = conflict.related.filter(item => item && typeof item.id === "string")
        .map(item => ({ value: item.id, label: [item.name, item.phase || "期名未提供", item.district, item.businessArea].filter(Boolean).join(" · ") }));
    });
    preview.value = next; previewSource.value = source; showImport.value = true;
  } catch (error) { importError.value = errorText(error); }
  finally { importLoading.value = false; }
}
async function refreshPreview() {
  if (!preview.value) return;
  importLoading.value = true; importError.value = "";
  try { preview.value = await api.refreshDictionaryImport(preview.value.id); Object.keys(resolutions).forEach(key => delete resolutions[key]); }
  catch (error) { importError.value = errorText(error); }
  finally { importLoading.value = false; }
}
async function checkPublishState() {
  if (!preview.value) return;
  importLoading.value = true;
  try {
    preview.value = await api.dictionaryImportDetail(preview.value.id);
    if (preview.value.state === "published") { importError.value = ""; await dictionaryQuery.refetch(); await loadVersions(); message.success("已回查确认，此批字典已发布"); }
    else message.info("已回查，此批仍为待发布状态，当前线上版本保持不变");
  } catch (error) { importError.value = errorText(error); }
  finally { importLoading.value = false; }
}
function resolutionOptions(conflict: DictionaryImportConflict) {
  if (conflict.base !== undefined && conflict.user !== undefined && conflict.incoming !== undefined) return [
    { label: "保留用户来源修正", value: "keep_user" }, { label: "使用本次来源更新", value: "use_source" }, { label: "手工整理来源修正", value: "manual" },
  ];
  if (/identity|duplicate|ambiguous_identity|mapping|new_record/.test(conflict.type)) return [
    { label: "关联原有楼盘", value: "map" }, { label: "确认作为新楼盘", value: "new" },
  ];
  return [{ label: /deactiv|removed|missing/.test(conflict.type) ? "已核对，确认拟停用" : "已核对，本次保留此情况", value: "confirm" }];
}
function chooseResolution(id: string, action: DictionaryResolution["action"] | null) {
  if (!action) { delete resolutions[id]; return; }
  resolutions[id] = { action, ...(action === "manual" ? { value: "" } : {}) };
}
async function findIdentity(conflict: DictionaryImportConflict) {
  identityLoading[conflict.id] = true;
  try {
    const result = await api.dictionary({ q: identitySearch[conflict.id] ?? "", page: 1, pageSize: 20 });
    identityOptions[conflict.id] = result.items.flatMap(group => group.records.map(record => ({ label: [record.name, record.phase || "期名未提供", record.district, record.businessArea].filter(Boolean).join(" · "), value: record.id })));
    if (!identityOptions[conflict.id].length) message.info("未找到原楼盘，请换一个名称或别名查询");
  } catch (error) { message.error(errorText(error)); }
  finally { identityLoading[conflict.id] = false; }
}
async function publish() {
  if (!preview.value || unresolved.value || publishing.value) return;
  publishing.value = true; importError.value = "";
  try {
    preview.value = await api.publishDictionaryImport(preview.value.id, preview.value.baseVersion, resolutions);
    await dictionaryQuery.refetch(); await loadVersions();
    message.success("字典已发布；用户补充别名保留，进行中清洗继续使用原字典版本");
  } catch (error) {
    if (error instanceof DictionaryRequestError && error.detail.preview) {
      preview.value = error.detail.preview as DictionaryImportPreview;
      Object.keys(resolutions).forEach(key => delete resolutions[key]);
      importError.value = `${errorText(error)}。已更新预览，当前字典有新修改，请重新核对全部处理结论。`;
    } else {
      importError.value = `${errorText(error)}。预览和处理选择已保留；字典版本变化时，请重新校验预览并核对。`;
      if (!(error instanceof DictionaryRequestError)) await checkPublishState();
    }
  }
  finally { publishing.value = false; }
}
async function loadVersions() {
  versionsLoading.value = true; versionsError.value = "";
  try { versions.value = (await api.dictionaryVersions()).items; }
  catch (error) { versionsError.value = errorText(error); }
  finally { versionsLoading.value = false; }
}
function openVersions() { showVersions.value = !showVersions.value; if (showVersions.value) void loadVersions(); }
onMounted(() => { if (isAdmin.value) void loadVersions(); });
</script>

<template>
  <div class="mb-6 flex flex-wrap items-start justify-between gap-4">
    <div><h1 class="text-3xl font-bold text-slate-800">楼盘字典</h1><p class="mt-2 text-slate-500">按小区名称或别名查找，点开楼盘即可查看全部栋座和单元。</p></div>
    <div v-if="isAdmin" class="flex flex-wrap gap-2"><n-button @click="showImport = !showImport">导入新版字典</n-button><n-button @click="openVersions">来源历史与恢复</n-button></div>
  </div>
  <n-card class="mb-5 shadow-sm">
    <form class="flex flex-wrap items-end gap-3" @submit.prevent="search()">
      <label class="min-w-64 flex-1"><span class="mb-1 block text-sm text-slate-600">小区名称或别名</span><n-input v-model:value="searchInput" placeholder="支持名称、名称加期名和全部有效别名" clearable /></label>
      <n-button type="primary" attr-type="submit" :loading="dictionaryQuery.isFetching.value">查询</n-button><n-button @click="search(true)">全部小区</n-button>
    </form>
    <div class="mt-3 flex flex-wrap gap-3">
      <n-select :value="district" :options="filterOptions(dictionaryQuery.data.value?.filters.districts)" placeholder="全部行政区" clearable class="!w-44" @update:value="updateFilter('district', $event)" />
      <n-select :value="businessArea" :options="filterOptions(dictionaryQuery.data.value?.filters.businessAreas)" placeholder="全部商圈" clearable filterable class="!w-44" @update:value="updateFilter('businessArea', $event)" />
      <n-select :value="phase" :options="filterOptions(dictionaryQuery.data.value?.filters.phases)" placeholder="全部期名" clearable filterable class="!w-44" @update:value="updateFilter('phase', $event)" /><n-checkbox v-model:checked="includeInactive" class="self-center" @update:checked="page = 1">包含已停用楼盘</n-checkbox>
    </div>
    <p class="mt-3 text-xs text-slate-500">用户补充别名与来源资料分别保存，来源更新和恢复保留补充内容。保存的修改供新的楼盘检查使用。</p>
    <n-alert v-if="draftCount" type="info" class="mt-3">有 {{ draftCount }} 条楼盘的编辑草稿，查询和翻页会保留草稿。<div class="mt-1 flex flex-wrap gap-2"><n-button v-for="(draft, id) in drafts" :key="id" size="tiny" @click="searchInput = draft.record.name; district = draft.record.district || null; businessArea = null; phase = null; includeInactive = true; search()">返回 {{ draft.record.name }}{{ draft.record.phase }}</n-button></div></n-alert>
  </n-card>
  <n-alert v-if="dictionaryQuery.error.value" type="error" class="mb-4">{{ errorText(dictionaryQuery.error.value) }} <n-button size="small" @click="dictionaryQuery.refetch()">重试查询</n-button></n-alert>
  <div class="mb-3 flex flex-wrap items-center justify-between gap-2"><span class="font-semibold text-slate-700">查询结果</span><span v-if="counts" class="text-sm text-slate-500">匹配 {{ dictionaryQuery.data.value?.total }} 个小区组、{{ counts.estates }} 条楼盘资料 · 本页 {{ counts.buildings }} 个栋座、{{ counts.units }} 个单元 · 字典版本 {{ dictionaryQuery.data.value?.dictionaryVersion }}</span></div>
  <p v-if="dictionaryQuery.isFetching.value && !dictionaryQuery.isPending.value" class="mb-2 text-sm text-slate-500" role="status">正在刷新，当前查询结果仍可查看。</p>
  <n-spin :show="dictionaryQuery.isPending.value && dictionaryQuery.isFetching.value">
    <div ref="dictionaryScroll" class="dictionary-scroll">
      <table v-if="groups.length || dictionaryQuery.data.value?.unassociated.length" class="dictionary-table">
        <colgroup><col style="width:160px"><col style="width:80px"><col style="width:120px"><col style="width:170px"><col style="width:260px"><col style="width:190px"><col style="width:130px"></colgroup>
        <thead><tr><th>小区名称</th><th>期名</th><th>行政区 / 商圈</th><th>系统别名</th><th>用户补充别名</th><th>栋座与单元</th><th>操作</th></tr></thead>
        <template v-for="group in groups" :key="group.key">
          <tbody v-for="record in group.records" :key="record.id" class="dictionary-record">
            <tr class="dictionary-main-row">
                <td><strong>{{ record.name }}</strong><n-tag v-if="!record.active" type="warning" size="small">已停用</n-tag></td>
                <td>{{ unitText(record.phase) }}</td>
                <td><span class="text-xs text-slate-500">行政区</span><div>{{ unitText(record.district) }}</div><span class="mt-2 block text-xs text-slate-500">商圈</span><div>{{ unitText(record.businessArea) }}</div></td>
                <td><div class="whitespace-pre-wrap">{{ unitText(currentRecord(record).sourceAlias) }}</div><div v-if="currentRecord(record).sourceOverride !== null" class="mt-3 rounded bg-amber-50 p-2 text-xs text-amber-900">本地修正：{{ currentRecord(record).sourceOverride || '已屏蔽系统别名' }}</div></td>
                <td>
                  <div v-if="drafts[record.id]" class="space-y-3">
                    <label class="block text-xs text-slate-500">补充别名，每行一个。清空后保存会删除补充层的别名。<n-input v-model:value="drafts[record.id].aliases" class="mt-1" type="textarea" :autosize="{ minRows: 4 }" placeholder="填写全部补充别名" :disabled="drafts[record.id].saving" /></label>
                    <n-checkbox v-model:checked="drafts[record.id].overrideEnabled" :disabled="drafts[record.id].saving">本地修正系统别名</n-checkbox>
                    <label v-if="drafts[record.id].overrideEnabled" class="block text-xs text-slate-500">修正后的系统别名（留空即屏蔽全部系统别名）<n-input v-model:value="drafts[record.id].override" class="mt-1" type="textarea" :autosize="{ minRows: 2 }" :disabled="drafts[record.id].saving" /></label>
                    <n-alert v-if="drafts[record.id].error" type="warning">{{ drafts[record.id].error }}</n-alert>
                    <n-alert v-if="drafts[record.id].latest" type="warning"><div>他人已修改此楼盘。你的输入已保留。</div><div class="mt-2 text-xs">当前补充别名：{{ drafts[record.id].latest?.extraAliases.join('、') || '无' }}<br>当前来源修正：{{ drafts[record.id].latest?.sourceOverride === null ? '使用来源原值' : drafts[record.id].latest?.sourceOverride || '已屏蔽系统别名' }}</div><n-button size="small" class="mt-2" @click="rebaseDraft(record.id)">保留草稿，重新核对最新版本</n-button></n-alert>
                    <n-alert v-if="drafts[record.id].conflicts.length" type="warning"><p>下列别名与其他楼盘共享，请核对归属：</p><ul class="mt-1 list-disc pl-4"><li v-for="(conflict, i) in drafts[record.id].conflicts" :key="conflict.key || conflict.id || i">{{ conflictLabel(conflict) }}</li></ul><n-button v-if="!drafts[record.id].latest" class="mt-2" size="small" :loading="drafts[record.id].saving" @click="saveAliases(record.id, true)">已核对，保存共享别名</n-button></n-alert>
                  </div>
                  <div v-else-if="currentRecord(record).extraAliases.length" class="flex flex-wrap gap-1"><span v-for="alias in currentRecord(record).extraAliases" :key="alias" class="dictionary-alias">{{ alias }}</span></div>
                  <span v-else class="text-slate-400">暂无补充别名</span>
                </td>
              <td class="dictionary-building-overview"><template v-if="record.rows.length"><div class="font-medium text-slate-700">{{ record.buildingCount }} 个栋座 · {{ record.unitCount }} 个单元</div><p class="mt-1 text-xs text-slate-500">{{ record.rawUnitCount }} 条来源资料</p><n-button class="mt-3" size="small" secondary :aria-expanded="!!buildingsExpanded[record.id]" @click="toggleBuildings(record.id, $event)">{{ buildingsExpanded[record.id] ? '收起栋座单元' : '查看栋座单元' }}</n-button></template><span v-else class="text-slate-400">未提供资料</span></td>
              <td><div class="flex flex-col items-start gap-2"><template v-if="drafts[record.id]"><n-button size="small" type="primary" :disabled="!!drafts[record.id].latest" :loading="drafts[record.id].saving" @click="saveAliases(record.id)">保存别名</n-button><n-button size="small" :disabled="drafts[record.id].saving" @click="delete drafts[record.id]">取消</n-button></template><n-button v-else size="small" secondary @click="startEdit(currentRecord(record))">编辑别名</n-button><n-button size="tiny" quaternary @click="toggleDetails(record)">{{ expanded[record.id] ? '收起核对资料' : '来源与修改记录' }}</n-button></div></td>
            </tr>
            <tr v-if="buildingsExpanded[record.id]" class="dictionary-cards-row"><td colspan="7" class="dictionary-expanded-cell"><div class="dictionary-inline-panel"><DictionaryBuildingCards :rows="record.rows" :title="[record.name, record.phase].filter(Boolean).join(' · ')" /></div></td></tr>
            <tr v-if="currentRecord(record).warnings?.length"><td colspan="7" class="!bg-amber-50/60"><div class="text-xs text-amber-900"><div v-for="(warning, i) in currentRecord(record).warnings" :key="warning.id || i" class="mb-1 last:mb-0">{{ conflictLabel(warning) }}</div><div class="mt-2 text-amber-700">已有共享名称保留多个匹配候选，楼盘资料分别维护；本提示不会阻止正常保存。</div></div></td></tr><tr v-if="expanded[record.id]"><td colspan="7" class="!bg-slate-50"><n-spin :show="!!detailLoading[record.id]"><n-alert v-if="detailErrors[record.id]" type="error">{{ detailErrors[record.id] }}</n-alert><div class="grid gap-5 lg:grid-cols-2"><div><strong class="text-sm">楼盘来源全部字段</strong><dl class="mt-2 grid grid-cols-[100px_1fr] gap-x-3 gap-y-1 text-xs"><template v-for="(value, key) in currentRecord(record).sourceFields" :key="key"><dt class="text-slate-500">{{ key }}</dt><dd class="whitespace-pre-wrap break-words">{{ detailText(value) }}</dd></template></dl><div class="mt-3 text-xs text-slate-500">当前有效别名：{{ currentRecord(record).effectiveAliases.join('、') || '无' }}<br>记录修订：{{ currentRecord(record).revision }}</div></div><div><strong class="text-sm">别名修改记录</strong><p v-if="!currentRecord(record).history?.length" class="mt-2 text-xs text-slate-500">暂无修改记录</p><div v-for="(event, i) in currentRecord(record).history" :key="event.id ?? i" class="mt-2 border-b pb-2 text-xs"><div>{{ dictionaryTime(event.createdAt ?? event.created_at) }} · {{ actorName(event.actor) }} · {{ actionLabels[event.action || ''] || event.action }}</div><div class="mt-1 whitespace-pre-wrap">修改前：{{ detailText(event.before) }}<br>修改后：{{ detailText(event.after) }}</div><n-button v-if="event.action === 'aliases' && event.id" size="tiny" class="mt-2" title="撤销本条别名增删，保留后续新增别名；后续来源修正需手工核对" :disabled="!!drafts[record.id]" :loading="undoStates[record.id]?.loading && undoStates[record.id]?.eventId === String(event.id)" @click="undoChange(record, String(event.id))">撤销此条修改</n-button></div><n-alert v-if="undoStates[record.id]?.error" type="warning" class="mt-3">{{ undoStates[record.id].error }}<ul v-if="undoStates[record.id].conflicts.length" class="mt-2 list-disc pl-4"><li v-for="(conflict, i) in undoStates[record.id].conflicts" :key="conflict.id || i">{{ conflictLabel(conflict) }}</li></ul><n-button v-if="undoStates[record.id].conflicts.length" size="small" class="mt-2" :loading="undoStates[record.id].loading" @click="undoChange(record, undoStates[record.id].eventId, true)">已核对共享别名，确认撤销</n-button></n-alert></div></div></n-spin></td></tr>
          </tbody>
        </template>
        <tbody v-if="dictionaryQuery.data.value?.unassociated.length" class="dictionary-record dictionary-unassociated">
          <tr><td colspan="7" class="!bg-amber-50"><div class="dictionary-inline-panel flex flex-wrap items-center justify-between gap-3"><div><strong class="text-amber-900">{{ dictionaryQuery.data.value.unassociated.length }} 条待核对资料</strong><p class="mt-1 text-xs text-amber-700">来源资料无法唯一关联楼盘，保留原值供核对。</p></div><n-button size="small" :aria-expanded="unassociatedExpanded" @click="toggleUnassociated">{{ unassociatedExpanded ? '收起待核对资料' : '查看待核对资料' }}</n-button></div></td></tr>
          <tr v-if="unassociatedExpanded" class="dictionary-cards-row"><td colspan="7" class="dictionary-expanded-cell"><div class="dictionary-inline-panel"><div class="dictionary-unassociated-grid"><article v-for="(row, i) in dictionaryQuery.data.value.unassociated" :key="`unassociated-${i}`" class="dictionary-unassociated-card"><strong>{{ row.sourceFields['楼盘'] || row.sourceFields['小区'] || '小区未提供' }}</strong><p class="mt-1 text-xs text-slate-500">期名：{{ detailText(row.sourceFields['期名']) }} · 行政区：{{ detailText(row.sourceFields['行政区']) }} · 商圈：{{ detailText(row.sourceFields['商圈']) }}</p><div class="mt-3">栋座：{{ unitText(row.building) }}<br>单元：{{ unitText(row.unit) }}<span v-if="String(row.unit) === '0'" class="ml-1 text-xs text-slate-500">来源原值</span></div><div class="mt-2 text-xs text-slate-500">{{ row.rawCount }} 条来源</div><details class="mt-3 text-xs"><summary class="cursor-pointer text-purple-700">核对全部来源字段</summary><pre class="mt-2 whitespace-pre-wrap break-words">{{ detailText(row.sourceFields) }}</pre></details></article></div></div></td></tr>
        </tbody>
      </table>
      <n-empty v-else class="py-12" :description="dictionaryQuery.error.value ? '查询未完成，请重试' : dictionaryQuery.isPending.value ? '正在读取字典' : '未找到匹配的小区，请检查名称或别名'" />
    </div>
  </n-spin>
  <div class="mt-4 flex flex-wrap items-center justify-between gap-3"><p class="text-xs text-slate-500">每条楼盘资料一行，栋座和全部单元点开查看。{{ dictionaryQuery.data.value?.exactQuery ? '精确小区查询展示全部匹配行政区、期名和单元。' : '按小区名称与行政区分组翻页，全部期名及其栋座、单元保持在同一页。' }}</p><n-pagination v-if="!dictionaryQuery.data.value?.exactQuery" :page="page" :page-size="pageSize" :item-count="dictionaryQuery.data.value?.total ?? 0" :disabled="dictionaryQuery.isFetching.value" @update:page="page = $event" /></div>

  <n-card v-if="isAdmin && showImport" title="来源字典导入与发布" class="mt-8 shadow-sm">
    <n-alert type="info" class="mb-4">全量更新两份来源资料。仅上传一份时，明确勾选沿用另一份当前文件；先检查差异与冲突，再发布统一版本。用户补充别名始终保留。</n-alert>
    <div class="grid gap-4 md:grid-cols-2"><label class="block"><span class="mb-2 block font-medium">楼盘资料文件</span><input type="file" accept=".xlsx" class="block w-full text-sm" :disabled="importLoading || publishing" @change="selectFile('estate', $event)"><n-checkbox v-model:checked="useCurrentEstate" class="mt-2" :disabled="!!estateFile || importLoading || publishing" @update:checked="preview = undefined">沿用当前楼盘资料文件</n-checkbox></label><label class="block"><span class="mb-2 block font-medium">栋座单元文件</span><input type="file" accept=".xlsx" class="block w-full text-sm" :disabled="importLoading || publishing" @change="selectFile('unit', $event)"><n-checkbox v-model:checked="useCurrentUnit" class="mt-2" :disabled="!!unitFile || importLoading || publishing" @update:checked="preview = undefined">沿用当前栋座单元文件</n-checkbox></label></div>
    <div class="mt-4 flex flex-wrap gap-2"><n-button type="primary" :disabled="!canPreview || publishing" :loading="importLoading" @click="makePreview({ kind: 'import' })">生成导入预览</n-button><n-button v-if="preview && preview.state !== 'published'" :disabled="publishing" :loading="importLoading" @click="refreshPreview">重新校验当前预览</n-button><n-button v-if="preview" :disabled="publishing" :loading="importLoading" @click="checkPublishState">回查发布状态</n-button></div>
    <n-alert v-if="importError" type="error" class="mt-4">{{ importError }}</n-alert>
    <section v-if="preview" class="mt-5"><div class="flex flex-wrap items-center justify-between gap-2"><h3 class="font-semibold">{{ previewSource.kind === 'restore' ? '恢复来源版本预览' : '导入差异预览' }} · 基于字典版本 {{ preview.baseVersion }}</h3><n-tag :type="preview.state === 'published' ? 'success' : 'warning'">{{ preview.state === 'published' ? `已发布为版本 ${preview.publishedVersion}` : `还有 ${unresolved} 项待处理` }}</n-tag></div>
      <div class="mt-3 flex flex-wrap gap-2"><n-tag v-for="(value, key) in preview.summary" :key="key" :bordered="false">{{ summaryLabels[key] || key }}：{{ value }}</n-tag></div>
      <div v-for="conflict in preview.conflicts" :key="conflict.id" class="mt-4 rounded-lg border border-amber-200 bg-amber-50/50 p-4"><h4 class="font-semibold text-amber-900">{{ conflict.message }}</h4><div class="mt-1 text-xs text-slate-500">{{ conflictTypeLabels[conflict.type] || conflict.type }}{{ conflict.name ? ` · ${conflict.name}` : '' }}{{ conflict.sourceRow ? ` · 来源第 ${conflict.sourceRow} 行` : '' }}</div><dl v-if="conflict.incomingFields" class="mt-3 grid grid-cols-[100px_1fr] gap-1 rounded bg-white p-3 text-sm"><template v-for="(value, key) in conflict.incomingFields" :key="key"><dt class="text-slate-500">{{ key }}</dt><dd class="whitespace-pre-wrap break-words">{{ detailText(value) }}</dd></template></dl><div v-if="conflict.rawCount" class="mt-2 text-xs text-slate-500">{{ conflict.rawCount }} 条来源待核对</div><div v-if="conflict.updatedBy || conflict.updatedAt" class="mt-2 text-xs text-slate-500">用户修正：{{ actorName(conflict.updatedBy) }} · {{ dictionaryTime(conflict.updatedAt) }}</div><div v-if="conflict.sourceOverride !== undefined && conflict.sourceOverride !== null" class="mt-2 text-sm">保留的本地来源修正：{{ conflict.sourceOverride || '已屏蔽来源别名' }}</div><div v-if="conflict.base !== undefined || conflict.user !== undefined || conflict.incoming !== undefined" class="mt-3 grid gap-3 md:grid-cols-3"><div class="rounded bg-white p-3"><strong class="text-xs text-slate-500">上次来源 B</strong><div class="mt-1 whitespace-pre-wrap break-words text-sm">{{ detailText(conflict.base) }}</div></div><div class="rounded bg-white p-3"><strong class="text-xs text-slate-500">当前用户来源修正 U</strong><div class="mt-1 whitespace-pre-wrap break-words text-sm">{{ detailText(conflict.user) }}</div></div><div class="rounded bg-white p-3"><strong class="text-xs text-slate-500">本次来源 N</strong><div class="mt-1 whitespace-pre-wrap break-words text-sm">{{ detailText(conflict.incoming) }}</div></div></div><div v-if="conflict.extraAliases" class="mt-2 text-sm">独立保留的补充别名：{{ conflict.extraAliases.join('、') || '无' }}</div><details v-if="conflict.related" class="mt-2 text-sm"><summary class="cursor-pointer text-purple-700">关联资料</summary><pre class="mt-1 whitespace-pre-wrap break-words text-xs">{{ detailText(conflict.related) }}</pre></details>
        <n-select :value="resolutions[conflict.id]?.action ?? null" :options="resolutionOptions(conflict)" class="mt-3 !max-w-lg" clearable placeholder="选择核对结论" :disabled="preview.state === 'published' || publishing" @update:value="chooseResolution(conflict.id, $event)" />
        <n-input v-if="resolutions[conflict.id]?.action === 'manual'" v-model:value="resolutions[conflict.id].value" type="textarea" class="mt-2 !max-w-lg" placeholder="整理后的来源修正，留空表示屏蔽来源别名；补充别名继续保留" :disabled="preview.state === 'published' || publishing" />
        <div v-if="resolutions[conflict.id]?.action === 'map'" class="mt-2 max-w-2xl"><div class="flex gap-2"><n-input v-model:value="identitySearch[conflict.id]" placeholder="查询原有楼盘名称或别名" :disabled="publishing" /><n-button :loading="identityLoading[conflict.id]" :disabled="publishing" @click="findIdentity(conflict)">查找原楼盘</n-button></div><n-select v-model:value="resolutions[conflict.id].estateId" :options="identityOptions[conflict.id] ?? []" class="mt-2" placeholder="明确选择对应的原楼盘，保留其补充别名" :disabled="publishing" /></div>
      </div>
      <details v-if="preview.changes.length" class="mt-4 text-sm"><summary class="cursor-pointer font-medium text-purple-700">查看全部差异明细（{{ preview.changes.length }} 条）</summary><div v-for="(change, i) in preview.changes" :key="i" class="mt-2 rounded border border-slate-200 p-3"><pre class="whitespace-pre-wrap break-words text-xs">{{ detailText(change) }}</pre></div></details>
      <div v-if="preview.state !== 'published'" class="mt-5 flex flex-wrap items-center gap-3"><n-button type="primary" :loading="publishing" :disabled="unresolved > 0 || importLoading" @click="publish">发布已核对版本</n-button><span class="text-xs text-slate-500">发布前会重新检查版本和用户修改。失败时保留当前线上版本。</span></div>
    </section>
  </n-card>
  <n-card v-if="isAdmin && showVersions" title="来源历史与恢复" class="mt-5 shadow-sm"><n-alert type="info" class="mb-4">恢复只更新来源资料，继续保留最新补充别名。恢复也需要生成预览、核对来源修正和关联问题后发布。</n-alert><n-alert v-if="versionsError" type="error" class="mb-3">{{ versionsError }}</n-alert><n-spin :show="versionsLoading"><div class="overflow-x-auto"><table class="w-full min-w-[720px] text-left text-sm"><thead><tr class="border-b text-slate-500"><th class="p-3">来源版本</th><th class="p-3">时间（北京时间）</th><th class="p-3">操作 / 操作人</th><th class="p-3">来源文件</th><th class="p-3">恢复</th></tr></thead><tbody><tr v-for="version in versions" :key="version.id" class="border-b"><td class="p-3">{{ version.id }}<n-tag v-if="version.current" type="success" size="small" class="ml-2">当前版本</n-tag></td><td class="p-3">{{ dictionaryTime(version.createdAt) }}</td><td class="p-3">{{ actionLabels[version.action] || version.action }}<div class="text-xs text-slate-500">{{ actorName(version.actor) }}</div></td><td class="p-3"><a class="text-purple-700" :href="`/api/dictionary/versions/${version.id}/files/estate`" target="_blank" rel="noopener">{{ version.files?.estate?.name || '楼盘资料' }}</a><br><a class="text-purple-700" :href="`/api/dictionary/versions/${version.id}/files/unit`" target="_blank" rel="noopener">{{ version.files?.unit?.name || '栋座单元' }}</a></td><td class="p-3"><n-button size="small" :loading="importLoading && previewSource.kind === 'restore' && previewSource.id === version.id" :disabled="publishing" @click="makePreview({ kind: 'restore', id: version.id })">生成恢复预览</n-button></td></tr></tbody></table></div><n-empty v-if="!versions.length" class="py-5" description="暂无来源版本" /></n-spin></n-card>
</template>

<style scoped>
.dictionary-scroll { overflow: auto; container-type: inline-size; border: 1px solid #e2e8f0; border-radius: 10px; background: white; max-height: 72vh; }
.dictionary-table { width: 100%; min-width: 1110px; border-collapse: separate; border-spacing: 0; table-layout: fixed; font-size: 13px; color: #334155; }
.dictionary-table th { position: sticky; top: 0; z-index: 2; background: #f8fafc; padding: 12px; text-align: left; font-weight: 500; color: #64748b; border-bottom: 1px solid #e2e8f0; }
.dictionary-table td { padding: 12px; vertical-align: top; border-bottom: 1px solid #eef2f6; overflow-wrap: anywhere; }
.dictionary-record + .dictionary-record tr:first-child td { border-top: 2px solid #e2e8f0; }
.dictionary-alias { padding: 3px 7px; border-radius: 4px; background: #f3eafb; color: #6510ad; font-size: 12px; white-space: pre-wrap; overflow-wrap: anywhere; }
.dictionary-main-row:hover { background: #fdfaff; }
.dictionary-table .dictionary-expanded-cell { background: #f8fafc; padding: 16px 12px; }
.dictionary-inline-panel { width: min(100%, calc(100cqw - 24px)); max-width: 100%; min-width: 0; }
.dictionary-unassociated-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 250px), 1fr)); align-items: start; gap: 12px; max-height: min(480px, 60vh); overflow: auto; padding: 1px 4px 4px 1px; overscroll-behavior: contain; }
.dictionary-unassociated-card { padding: 14px; border: 1px solid #fcd9a1; border-radius: 10px; background: white; }
</style>
