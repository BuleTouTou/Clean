<script setup lang="ts">
import { useRoute } from "vue-router";
import { onBeforeUnmount, onMounted, ref, watch, computed } from "vue";
import { useMutation } from "@tanstack/vue-query";
import { NAlert, NButton, NCard, NCollapse, NCollapseItem, NInput, NModal, NPagination, NSelect, NSpace, NSpin, NTag, useMessage } from "naive-ui";
import { api, type UnitReviewItem, type UnitReviewDetail, type UnitSummary, type UnitConfirmation } from "../api";
import { dictionaryOptions, validateConfirmation, batchCandidates } from "../unit-review";

const route = useRoute();
const props = defineProps<{ taskId: string }>();
const emit = defineEmits<{ complete: [UnitSummary]; blocked: [boolean]; refresh: [] }>();
const message = useMessage();
const busy = ref(false);
const stage = ref("");
const error = ref("");
const ready = ref(false);
const q = ref("");
const state = ref<"pending" | "auto" | "manual" | "all">("pending");
const page = ref(1);
const total = ref(0);
const items = ref<UnitReviewItem[]>([]);
const summary = ref<UnitSummary | null>(null);
const revision = ref(0);
const drafts = ref<Record<string, UnitConfirmation>>({});
const edited = ref<Record<string, UnitReviewItem>>({});
const details = ref<Record<string, UnitReviewDetail>>({});
const batch = ref<UnitReviewItem[] | null>(null);
const excluded = ref(0);
const showRefresh = ref(false);
let disposed = false;
let sequence = 0;
onBeforeUnmount(() => { disposed = true; sequence++; emit("blocked", false); });
const dirtyCount = computed(() => Object.keys(drafts.value).length);
watch([busy, dirtyCount], () => emit("blocked", busy.value || dirtyCount.value > 0), { immediate: true });
const saveMutation = useMutation({ mutationFn: (changes: Record<string, UnitConfirmation>) => api.confirmUnits(props.taskId, { revision: revision.value, changes }) });

function reason(e: unknown) { return e instanceof Error ? e.message : "操作失败，请稍后重试"; }
async function load() {
  const request = ++sequence;
  busy.value = true;
  try {
    const result = await api.unitReview(props.taskId, q.value, state.value, page.value);
    if (disposed || request !== sequence) return;
    items.value = result.items; total.value = result.total; summary.value = result.summary;
    if (!dirtyCount.value) revision.value = result.revision;
    error.value = "";
  } catch (e) { if (request === sequence) error.value = reason(e); }
  finally { if (request === sequence) busy.value = false; }
}

async function initialize() {
  busy.value = true; error.value = "";
  try {
    let job = await api.unitStatus(props.taskId);
    if (job.state === "idle" || job.state === "failed") job = await api.analyzeUnits(props.taskId);
    while (!disposed && ["queued", "processing"].includes(job.state)) {
      stage.value = `${job.stage} ${job.completed}/${job.total}`;
      await new Promise((resolve) => setTimeout(resolve, 700));
      if (!disposed) job = await api.unitStatus(props.taskId);
    }
    if (disposed) return;
    if (job.state !== "complete") throw new Error(job.error || "单元分析失败");
    ready.value = true; stage.value = "";
    await load();
  } catch (e) { error.value = reason(e); busy.value = false; }
}
onMounted(initialize);
watch([q, state], () => { page.value = 1; if (ready.value) load(); });
watch(page, () => { if (ready.value) load(); });

function draft(item: UnitReviewItem): UnitConfirmation {
  return drafts.value[item.key] ?? { mode: item.mode === "manual" ? "manual" : item.mode === "unmatched" ? "unmatched" : "dictionary", value: item.final, evidence: item.evidence || "" };
}
function edit(item: UnitReviewItem, patch: Partial<UnitConfirmation>) {
  drafts.value[item.key] = { ...draft(item), ...patch };
  edited.value[item.key] = item;
}
async function evidence(item: UnitReviewItem) {
  try { details.value[item.key] = await api.unitDetail(props.taskId, item.key); }
  catch (e) { message.error(reason(e)); }
}
async function save(changes = drafts.value) {
  if (Object.keys(changes).length > 50) { message.warning("一次最多保存50组，请先分批保存"); return false; }
  for (const [key, value] of Object.entries(changes)) {
    const issue = validateConfirmation(edited.value[key], value);
    if (issue) { message.warning(issue); return false; }
  }
  busy.value = true;
  try {
    const result = await saveMutation.mutateAsync(changes);
    revision.value = result.revision;
    // Read back the persisted decisions and counts before announcing success.
    await load();
    if (error.value) throw new Error(error.value);
    for (const key of Object.keys(changes)) { delete drafts.value[key]; delete edited.value[key]; delete details.value[key]; }
    message.success("单元确认已保存并回读");
    return true;
  } catch (e) { error.value = reason(e); message.error(error.value); return false; }
  finally { busy.value = false; }
}
function previewBatch(seed: UnitReviewItem) {
  batch.value = batchCandidates(items.value, seed);
  excluded.value = items.value.length - batch.value.length;
}
async function applyBatch() {
  if (!batch.value?.length) return;
  const changes: Record<string, UnitConfirmation> = {};
  for (const item of batch.value) { edited.value[item.key] = item; changes[item.key] = { mode: "dictionary", value: item.final, evidence: "同一明确规则批量确认" }; }
  // Keep the complete batch draft available if the save fails.
  drafts.value = { ...drafts.value, ...changes };
  if (await save(changes)) batch.value = null;
}
async function continueToExport() {
  if (dirtyCount.value) { message.warning("请先保存当前修改，或明确放弃草稿后继续"); return; }
  await load();
  if (!error.value && summary.value) emit("complete", summary.value);
}
function discardDrafts() { drafts.value = {}; edited.value = {}; details.value = {}; load(); }
async function refreshDictionary() {
  busy.value = true;
  try {
    const result = await api.refreshUnitDictionary(props.taskId);
    showRefresh.value = false;
    if (result.changed) emit("refresh");
    else message.info("当前批次已经使用最新字典，已保存确认保持不变");
  } catch (e) { message.error(reason(e)); }
  finally { busy.value = false; }
}
</script>

<template>
  <n-card title="单元复核" class="shadow-sm">
    <n-alert class="mb-4">数字只统一写法，保留单元编号。字典为“无单元”时，导入用0单元；拆分来源不能仅凭当前文件将1单元转0，须核实完整来源并填写依据。开启复用时，成功保存的人工确认会记住；未核验记录可保留异常后导出。</n-alert>
    <n-alert v-if="error" type="error" class="mb-4">{{ error }} <n-button size="small" @click="ready ? load() : initialize()">重试</n-button></n-alert>
    <div v-if="summary" class="mb-5 flex flex-wrap gap-3">
      <n-tag type="success">自动通过 {{ summary.auto }} 行</n-tag>
      <n-tag type="info">人工核实 {{ summary.manual }} 行</n-tag>
      <n-tag type="warning">仍未核验 {{ summary.unverified }} 行</n-tag>
      <n-tag>共 {{ summary.totalGroups }} 个单元组 · {{ summary.totalRows }} 行</n-tag>
    </div>
    <n-space class="mb-4">
      <n-button :disabled="busy || !!dirtyCount" @click="showRefresh = true">采用新版字典重新分析</n-button>
      <n-input v-model:value="q" placeholder="搜索小区、栋座或单元" :disabled="!ready" />
      <n-select v-model:value="state" class="!w-44" :disabled="!ready" :options="[{ label: '待核对', value: 'pending' }, { label: '自动通过', value: 'auto' }, { label: '人工核实', value: 'manual' }, { label: '全部', value: 'all' }]" />
    </n-space>
    <n-spin :show="busy" :description="stage || undefined">
      <p v-if="ready && !items.length" class="my-5 text-slate-500">当前筛选没有单元记录。</p>
      <div v-for="item in items" :key="item.key" class="mb-4 rounded-lg border p-4">
        <div class="mb-3 flex flex-wrap items-center gap-3">
          <b>{{ item.estate || item.rawCommunity }} · {{ item.building || item.rawBuilding || '栋座未确认' }}</b>
          <n-tag :type="item.status === 'auto' ? 'success' : item.status === 'manual' ? 'info' : 'warning'">{{ item.status === 'auto' ? '自动通过' : item.status === 'manual' ? '人工核实' : '未核验' }}</n-tag>
          <span class="text-sm text-slate-500">影响 {{ item.rowCount }} 行 · {{ item.coverage === 'covered' ? '字典已覆盖' : '字典未覆盖' }}</span>
        </div>
        <p class="mb-2 text-sm">原始小区：{{ item.rawCommunity }} · 期名：{{ item.phase || '未提供' }} · 原始栋座：{{ item.rawBuilding || '空白' }}</p>
        <p class="mb-2">原始单元：{{ item.rawUnit || '空白' }} → 规范值：{{ item.normalized || '空白' }} → 建议值：{{ item.suggested || '空白' }}</p>
        <p class="mb-2 text-sm">字典单元：{{ item.dictionaryUnits.map(v => v || '未提供').join('、') || '未提供' }}</p>
        <p class="mb-3 text-sm text-slate-600">{{ item.basis }}</p>
        <p class="mb-3 text-sm">整批该栋 {{ item.sourceUnitCount }} 个源单元：{{ item.sourceUnits.join('、') || '未知' }}{{ item.sourceUnitCount > 50 ? '（前50个，展开可查看完整依据）' : '' }}；未知 {{ item.unknownCount }} 项</p>
        <n-space class="mb-3">
          <n-select class="!w-44" :value="draft(item).mode" :options="[{ label: '选择字典单元', value: 'dictionary' }, { label: '人工核实', value: 'manual' }, { label: '暂不匹配', value: 'unmatched' }]" @update:value="mode => edit(item, { mode })" />
          <n-select v-if="draft(item).mode === 'dictionary'" class="!w-52" :value="draft(item).value" :options="dictionaryOptions(item).map(v => ({ label: v, value: v }))" placeholder="选择最终单元" @update:value="value => edit(item, { value })" />
          <n-input v-if="draft(item).mode === 'manual'" class="!w-52" :value="draft(item).value" maxlength="100" placeholder="填写核实后的单元" @update:value="value => edit(item, { value })" />
          <n-button v-if="item.status === 'auto'" size="small" :disabled="busy || dirtyCount > 0" @click="previewBatch(item)">预览本页同规则批量确认</n-button>
        </n-space>
        <n-input v-if="draft(item).mode === 'manual'" class="mb-3" :value="draft(item).evidence || ''" maxlength="500" placeholder="填写核实依据，仅填写单元值不能清除异常" @update:value="evidence => edit(item, { evidence })" />
        <p class="mb-2 text-sm">最终单元：{{ draft(item).mode === 'unmatched' ? item.normalized || '空白' : draft(item).value || '待填写' }} <span v-if="drafts[item.key]" class="text-amber-700">（待保存）</span></p>
        <n-collapse @update:expanded-names="names => { if (names.length) evidence(item); }">
          <n-collapse-item title="查看字典与整批统计依据" :name="item.key">
            <p>字典来源固定为当前任务版本。字典原值：{{ item.dictionaryUnits.join('、') || '未提供' }}</p>
            <template v-if="details[item.key]">
              <p v-if="item.sourceUnitCount > 50" class="break-all">完整源单元集合：{{ details[item.key].sourceUnits.join('、') }}</p>
              <p class="break-all">本组源行号：{{ details[item.key].rows.join('、') }}</p>
              <p class="break-all">整栋统计源行号：{{ details[item.key].sourceRows.join('、') }}</p>
              <p v-if="details[item.key].actor">确认人：{{ details[item.key].actor }} · {{ details[item.key].confirmedAt }}</p>
            </template>
          </n-collapse-item>
        </n-collapse>
      </div>
    </n-spin>
    <n-pagination v-if="total > 20" v-model:page="page" :page-size="20" :item-count="total" show-quick-jumper class="mb-5" />
    <div class="mt-5 flex flex-wrap justify-end gap-3">
      <n-button v-if="dirtyCount" :disabled="busy" @click="discardDrafts">放弃 {{ dirtyCount }} 组未保存修改并重新加载</n-button>
      <n-button :disabled="busy || !dirtyCount" @click="save()">保存 {{ dirtyCount }} 组修改</n-button>
      <n-button type="primary" :disabled="busy || !ready || !!dirtyCount || !!error" @click="continueToExport">完成单元复核并继续</n-button>
    </div>
  </n-card>
  <n-modal v-if="route.path === '/'" v-model:show="showRefresh" preset="card" title="采用新版字典重新分析" class="!w-[min(580px,95vw)]" :mask-closable="false">
    <p class="mb-4">存在新版字典时，将撤销本批次的楼盘、栋座及单元确认，并返回楼盘审核重新核对。原始文件保留；没有新版时保持当前确认。</p>
    <n-space justify="end"><n-button :disabled="busy" @click="showRefresh = false">取消</n-button><n-button type="primary" :disabled="busy" @click="refreshDictionary">采用新版并重新核对</n-button></n-space>
  </n-modal>
  <n-modal v-if="route.path === '/'" :show="!!batch" preset="card" title="同规则批量确认预览" class="!w-[min(620px,95vw)]" @update:show="value => { if (!value && !busy) batch = null; }">
    <p class="mb-3">仅确认当前页符合相同规则的 {{ batch?.length || 0 }} 组；排除 {{ excluded }} 组。整栋单元数始终按整批源数据统计。</p>
    <p v-for="item in batch || []" :key="item.key" class="mb-2">{{ item.estate }} {{ item.building }}：{{ item.rawUnit }} → {{ item.final }}（{{ item.rowCount }}行）</p>
    <n-space justify="end"><n-button :disabled="busy" @click="batch = null">取消</n-button><n-button type="primary" :disabled="busy || !batch?.length" @click="applyBatch">确认并保存这些记录</n-button></n-space>
  </n-modal>
</template>
