<script setup lang="ts">
import { computed, h, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useQuery } from '@tanstack/vue-query';
import { NAlert, NButton, NCard, NCheckbox, NDataTable, NFormItem, NInput, NInputNumber, NModal, NPagination, NProgress, NSelect, NSpace, NSpin, NTabPane, NTabs, NTag, useMessage } from 'naive-ui';
import type { DataTableColumns } from 'naive-ui';
import { authState } from '../../auth';
import { phoneApi, labels, states, money, dateTime, columnLetter, suggestedColumns } from '../../phone';
import { usePhoneWorkspace } from '../../phone-workspace';
import type { TaskView, RowView, SheetPreview, ActionRequest, ProviderSettings, LedgerEntry } from '../../phone';

defineOptions({ name: 'PhoneDetectionWorkspace' });

type Provider = 'ALIYUN' | 'MIAODAYUN';

const route = useRoute(), router = useRouter(), message = useMessage();
const tab = ref('new'), operationBusy = ref(false), error = ref('');
const sessionUserId = authState.user?.id;
const workspace = usePhoneWorkspace({
  route, replace: target => router.replace(target), fromReport: phoneApi.fromReport,
  isCurrentSession: () => authState.user?.id === sessionUserId,
  onError: cause => { error.value = cause instanceof Error ? cause.message : '读取报告失败，请重试'; },
});
const { id } = workspace;
const busy = computed(() => operationBusy.value || workspace.importingReport.value);
const settingsQuery = useQuery({ queryKey: ['phone-settings'], queryFn: phoneApi.settings, refetchInterval: 3000 });
const settings = computed(() => settingsQuery.data.value);
const taskQuery = useQuery({ queryKey: computed(() => ['phone-task', id.value]), queryFn: () => phoneApi.task(id.value), enabled: computed(() => !!id.value), refetchInterval: 3000 });
const task = computed(() => taskQuery.data.value);
const historyPage = ref(1), ownerId = ref<number | null>(null), historyProvider = ref<Provider | null>(null);
const historyQuery = useQuery({ queryKey: computed(() => ['phone-history', historyPage.value, ownerId.value, historyProvider.value]), queryFn: () => phoneApi.history(historyPage.value, ownerId.value || undefined, historyProvider.value || undefined), refetchInterval: 10000 });
const page = ref(1), filter = ref('');
const rowsQuery = useQuery({ queryKey: computed(() => ['phone-rows', id.value, page.value, filter.value]), queryFn: () => phoneApi.rows(id.value, page.value, filter.value), enabled: computed(() => !!task.value && task.value.state !== 'draft' && !task.value.expired), refetchInterval: computed(() => ['running','queued','pausing','cancelling'].includes(task.value?.state || '') ? 3000 : false) });
const sheet = ref(''), headerRow = ref(1), startRow = ref(2), endRow = ref(2), columns = ref<number[]>([]), source = ref<SheetPreview>();
const selectedProvider = ref<Provider>('ALIYUN');
const budgetYuan = ref(0), pendingAction = ref<ActionRequest['action'] | ''>('');
const adminModal = ref(false), retention = ref(30);
type ProviderDraft = ProviderSettings & { unitYuan: number; accountYuan: number; taskYuan: number; providerName: string; usedCents: number; providerState: string; availableCount: number; confirmedCount: number; reservedCount: number; uncertainCount: number; countInitialized: boolean; calibrating: boolean; interfaceVerified: boolean; lastCalibratedAt: number | null };
const providerDrafts = ref<ProviderDraft[]>([]);
const verificationEvidence = ref(''), calibrationBalance = ref<number | null>(null), calibrationReason = ref('人工核对秒达云后台'), calibrationEvidence = ref('');
const ledgerModal = ref(false), ledgerRows = ref<LedgerEntry[]>([]);
const rowDetail = ref<RowView>();
let currentId = '', uploadKey = '', chosenFile: File | undefined;
const editable = computed(() => ['draft','ready'].includes(task.value?.state || ''));
const headers = computed(() => source.value?.preview[0] || []);
const columnOptions = computed(() => headers.value.map((label, i) => ({ label: `${columnLetter(i+1)} · ${label || '空表头'}`, value: i+1 })));
const providerOptions = computed(() => (settings.value?.providers || []).map(item => ({ label: `${item.providerName} · ${item.providerState}`, value: item.provider, disabled: false })));
const selectedProviderSettings = computed(() => settings.value?.providers.find(item => item.provider === selectedProvider.value));
const taskProviderSettings = computed(() => settings.value?.providers.find(item => item.provider === task.value?.provider));
const selectionDirty = computed(() => !!task.value && (selectedProvider.value !== task.value.provider || sheet.value !== task.value.sheet || headerRow.value !== task.value.headerRow || startRow.value !== task.value.startRow || endRow.value !== task.value.endRow || JSON.stringify([...columns.value].sort((a,b)=>a-b)) !== JSON.stringify(task.value.columns)));
const outstanding = computed(() => (task.value?.counts.PENDING || 0) + (pendingAction.value === 'retry' ? task.value?.counts.FAILED || 0 : 0));
const extraCost = computed(() => outstanding.value * (task.value?.unitCents || selectedProviderSettings.value?.unitCents || 0));
const progress = computed(() => { const count = task.value?.preview.unique || 0; return count ? Math.round(100 * (count-(task.value?.counts.PENDING || 0)-(task.value?.counts.RUNNING || 0))/count) : 100; });

async function run(operation: () => Promise<unknown>) {
  if (busy.value) return;
  operationBusy.value = true; error.value = '';
  try { await operation(); } catch (cause) { error.value = cause instanceof Error ? cause.message : '操作失败，请重试'; }
  finally { operationBusy.value = false; }
}
async function refresh() { await Promise.all([taskQuery.refetch(), rowsQuery.refetch(), historyQuery.refetch(), settingsQuery.refetch()]); }
async function openTask(value: TaskView) { tab.value = 'new'; page.value = 1; filter.value = ''; await workspace.openTask(value); }
async function newTask() {
  currentId = ''; source.value = undefined; error.value = '';
  await workspace.newTask();
}
watch(id, () => {
  tab.value = 'new'; page.value = 1; filter.value = '';
  pendingAction.value = ''; rowDetail.value = undefined;
});
async function sourcePreview(resetColumns = true) {
  if (!id.value || !sheet.value) return;
  const requestedId = id.value;
  const preview = await phoneApi.source(requestedId, sheet.value, headerRow.value);
  if (requestedId !== id.value) return;
  source.value = preview;
  if (resetColumns) columns.value = suggestedColumns(source.value.preview[0] || []);
}
watch(task, async value => {
  if (!value || currentId === value.id) return;
  currentId = value.id;
  selectedProvider.value = value.provider;
  sheet.value = value.sheet || value.preview.sheets?.[0]?.name || '';
  headerRow.value = value.headerRow;
  startRow.value = value.startRow;
  endRow.value = value.sheet ? value.endRow : value.preview.sheets?.[0]?.rows || 2;
  columns.value = value.columns;
  if (!value.expired) { try { await sourcePreview(!value.sheet); } catch (cause) { error.value = cause instanceof Error ? cause.message : '读取预览失败'; } }
}, { immediate: true });
watch(() => task.value?.state, (state, previous) => { if (state && state !== previous && state !== 'draft' && !task.value?.expired) void rowsQuery.refetch(); });
watch(filter, () => { page.value = 1; });
watch(ownerId, () => { historyPage.value = 1; });
watch(historyProvider, () => { historyPage.value = 1; });

async function upload(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0];
  if (!file) return;
  if (file.size > 20*1024*1024) { error.value = '文件不能超过 20MB'; return; }
  if (file !== chosenFile) { uploadKey = crypto.randomUUID(); chosenFile = file; }
  await run(async () => { const complete = workspace.beginTaskRequest(); await complete(await phoneApi.upload(file, uploadKey)); });
}
async function recheck() { await run(async () => { const complete = workspace.beginTaskRequest(); await complete(await phoneApi.clone(id.value, crypto.randomUUID())); }); }
async function precheck() { await run(async () => { const checked = await phoneApi.select(id.value, { provider: selectedProvider.value, sheet: sheet.value, headerRow: headerRow.value, startRow: startRow.value, endRow: endRow.value, columns: columns.value }); endRow.value = checked.endRow; await refresh(); message.success('预检完成，尚未调用收费接口'); }); }
function askAction(action: ActionRequest['action']) {
  pendingAction.value = action;
  if (task.value?.billingMode === 'AMOUNT') budgetYuan.value = ((task.value?.usedCents || 0) + extraCost.value) / 100;
}
async function executeAction() {
  if (!pendingAction.value) return;
  const action = pendingAction.value;
  await run(async () => {
    const confirming = ['start','resume','retry'].includes(action);
    const countMode = task.value?.billingMode === 'COUNT';
    await phoneApi.action(id.value, { action, budgetCents: countMode ? 0 : Math.round(budgetYuan.value*100),
      provider: confirming ? task.value?.provider : undefined,
      taskLimitCount: confirming && countMode ? task.value?.taskLimitCount : undefined,
      configVersion: confirming && countMode ? task.value?.configVersionSnapshot : undefined,
      idempotencyKey: confirming && countMode ? crypto.randomUUID() : '' });
    pendingAction.value = ''; await refresh();
  });
}
async function exportFile() { await run(async () => { const artifact = await phoneApi.export(id.value); const a = document.createElement('a'); a.href = artifact.downloadUrl; a.download = artifact.name; a.click(); await taskQuery.refetch(); message.success('三工作表结果快照已生成'); }); }
function configure() {
  if (settings.value) {
    retention.value = settings.value.retentionDays;
    providerDrafts.value = settings.value.providers.map(item => ({ provider: item.provider, enabled: item.enabled,
      billingMode: item.billingMode, unitCents: item.unitCents, limitCents: item.limitCents,
      taskLimitCents: item.taskLimitCents, taskLimitCount: item.taskLimitCount, qps: item.qps, configVersion: item.configVersion,
      unitYuan: (item.unitCents || 0)/100, accountYuan: (item.limitCents || 0)/100, taskYuan: (item.taskLimitCents || 0)/100,
      providerName: item.providerName, usedCents: item.usedCents || 0, providerState: item.providerState,
      availableCount: item.availableCount, confirmedCount: item.confirmedCount, reservedCount: item.reservedCount,
      uncertainCount: item.uncertainCount, countInitialized: item.countInitialized, calibrating: item.calibrating,
      interfaceVerified: item.interfaceVerified, lastCalibratedAt: item.lastCalibratedAt }));
  }
  adminModal.value = true;
}
async function saveConfig() { await run(async () => { await phoneApi.saveSettings({ providers: providerDrafts.value.map(item => item.billingMode === 'COUNT' ? ({ provider: item.provider, enabled: item.enabled, billingMode: 'COUNT', taskLimitCount: item.taskLimitCount, qps: item.qps, configVersion: item.configVersion }) : ({ provider: item.provider, enabled: item.enabled, billingMode: 'AMOUNT', unitCents: Math.round(item.unitYuan*100), limitCents: Math.round(item.accountYuan*100), taskLimitCents: Math.round(item.taskYuan*100), qps: item.qps, configVersion: item.configVersion })), retentionDays: retention.value }); adminModal.value = false; await settingsQuery.refetch(); message.success('服务商设置已保存'); }); }
async function verifyCountProvider(item: ProviderDraft) { await run(async () => { await phoneApi.recordVerification(item.provider, { verified: true, checkedAt: Date.now()/1000, evidence: verificationEvidence.value, reason: '人工核对既有接口验证证据', configVersion: item.configVersion || 1, idempotencyKey: crypto.randomUUID() }); verificationEvidence.value = ''; await settingsQuery.refetch(); configure(); message.success('接口核验记录已保存，未发起真实调用'); }); }
async function startCalibration(item: ProviderDraft) { await run(async () => { await phoneApi.startCalibration(item.provider, { reason: calibrationReason.value, configVersion: item.configVersion || 1, idempotencyKey: crypto.randomUUID() }); await settingsQuery.refetch(); configure(); }); }
async function completeCalibration(item: ProviderDraft) { await run(async () => { if (calibrationBalance.value === null) throw new Error('请填写供应商当前剩余次数'); await phoneApi.completeCalibration(item.provider, { availableCount: calibrationBalance.value, checkedAt: Date.now()/1000, evidence: calibrationEvidence.value, reason: calibrationReason.value, configVersion: item.configVersion || 1, idempotencyKey: crypto.randomUUID() }); calibrationBalance.value = null; calibrationEvidence.value = ''; await settingsQuery.refetch(); configure(); message.success('次数额度已校准'); }); }
async function cancelCalibration(item: ProviderDraft) { await run(async () => { await phoneApi.cancelCalibration(item.provider, { reason: '管理员取消本次校准', configVersion: item.configVersion || 1, idempotencyKey: crypto.randomUUID() }); await settingsQuery.refetch(); configure(); }); }
async function openLedger(item: ProviderDraft) { await run(async () => { ledgerRows.value = (await phoneApi.ledger(item.provider)).items; ledgerModal.value = true; }); }
function canSettleLedger(row: LedgerEntry) { return ['MARK_UNCERTAIN','LEASE_TO_UNCERTAIN'].includes(row.eventType) && !ledgerRows.value.some(item => item.attemptId === row.attemptId && ['CONFIRM_CONSUMED','CONFIRM_NOT_CONSUMED','RELEASE'].includes(item.eventType)); }
async function settleLedger(row: LedgerEntry, consumed: boolean) { const evidence = window.prompt('请输入不含手机号或密钥的可核验证据说明'); if (!evidence) return; const reason = window.prompt('请输入人工结算原因') || '人工核对供应商后台'; await run(async () => { const current = settings.value?.providers.find(item => item.provider === row.provider); await phoneApi.settleCountAttempt(row.attemptId, { consumed, evidence, reason, configVersion: current?.configVersion || 1, idempotencyKey: crypto.randomUUID() }); ledgerRows.value = (await phoneApi.ledger(row.provider as Provider)).items; await settingsQuery.refetch(); message.success('待确认占用已人工结算'); }); }
const resultColumns = computed<DataTableColumns<RowView>>(() => [
  { title: '原始行', key: 'row', width: 90, fixed: 'left' },
  ...(task.value?.headers || []).map((name, index) => ({ title: `${columnLetter(index+1)} · ${name}`, key: `column-${index}`, width: 180, ellipsis: { tooltip: true }, render: (row: RowView) => row.cells[index] })),
  { title: '号码状态', key: 'label', width: 300, fixed: 'right', render: (row: RowView) => h(NButton, { text: true, type: row.numbers.some(n => n.status === 'NOT_EXIST') ? 'error' : row.numbers.some(n => ['SHUTDOWN','POWER_OFF','SUSPECTED_POWER_OFF','SILENT','RISK','SUSPECTED_EMPTY'].includes(n.status)) ? 'warning' : row.numbers.every(n => n.status === 'NORMAL') ? 'success' : 'primary', style: 'white-space:normal;text-align:left;height:auto', onClick: () => { rowDetail.value = row; } }, { default: () => row.label }) },
]);
const historyColumns: DataTableColumns<TaskView> = [
  { title: '文件 / 检测任务', key: 'name', minWidth: 200, render: row => h(NButton, { text: true, type: 'primary', onClick: () => openTask(row) }, { default: () => row.name }) },
  { title: '状态', key: 'state', width: 110, render: row => states[row.state] || row.state },
  { title: '服务商', key: 'providerName', width: 100 },
  { title: '数据行 / 去重号码', key: 'counts', width: 170, render: row => `${row.preview.rows || 0} / ${row.preview.unique || 0}` },
  { title: '已占用额度', key: 'usedCents', width: 150, render: row => row.billingMode === 'COUNT' ? `${row.countUsage.occupied} 次` : money(row.usedCents) },
  { title: '创建时间（北京）', key: 'createdAt', width: 190, render: row => dateTime(row.createdAt) },
  ...(authState.user?.role === 'admin' ? [{ title: '用户 ID', key: 'ownerId', width: 100 }] : []),
];
</script>

<template>
  <div class="mb-6 flex flex-wrap items-start justify-between gap-4">
    <div><div class="text-sm font-semibold text-tsinghua">房源数据质量</div><h1 class="mt-2 text-3xl font-bold">号码检测</h1><p class="mt-2 text-slate-500">批量查询业主号码状态，原表末列展示检测结果。</p></div>
    <n-button v-if="authState.user?.role === 'admin'" @click="configure">服务商与额度设置</n-button>
  </div>
  <n-alert v-if="error || taskQuery.error.value || settingsQuery.error.value" type="error" class="mb-4">{{ error || taskQuery.error.value?.message || settingsQuery.error.value?.message }}</n-alert>
  <n-alert v-if="settings?.providers.some(item => !item.available)" type="warning" class="mb-4">不可用的服务商仍可用于上传和本地预检，但不能开始检测。请查看各服务商的阻断原因。</n-alert>
  <div v-if="settings" class="mb-5 grid gap-3 md:grid-cols-2"><div v-for="item in settings.providers" :key="item.provider" class="rounded-lg border border-slate-200 p-3 text-sm"><div class="flex justify-between"><strong>{{ item.providerName }}</strong><n-tag :type="item.available ? 'success' : 'warning'">{{ item.providerState }}</n-tag></div><div v-if="item.billingMode === 'AMOUNT'" class="mt-2 text-slate-500">{{ item.transmission }} · {{ money(item.unitCents || 0) }}/次 · 剩余额度 {{ money(Math.max(0, (item.limitCents || 0)-(item.usedCents || 0))) }}</div><div v-else class="mt-2 text-slate-500">{{ item.transmission }} · 按次消耗 · 本地可用 {{ item.availableCount }} 次<span v-if="item.lastCalibratedAt"> · 人工校准于 {{ dateTime(item.lastCalibratedAt) }}</span></div><div v-if="item.safeReason" class="mt-1 text-xs text-amber-700">{{ item.safeReason }}</div></div><div class="text-sm text-slate-500">新任务文件默认保存 {{ settings.retentionDays }} 天</div></div>
  <n-tabs v-model:value="tab" type="line" animated>
    <n-tab-pane name="new" tab="新建检测 / 当前任务">
      <n-spin :show="busy">
        <n-card v-if="!id" class="mt-4" title="选择房源文件">
          <label class="block cursor-pointer rounded-xl border-2 border-dashed border-slate-200 bg-slate-50 p-12 text-center hover:border-purple-400">
            <span class="block text-lg font-semibold">上传房源表，开始免费预检</span><span class="my-3 block text-slate-500">XLSX、CSV 或 XLS · 最大 20MB · 最多 50,000 行</span>
            <input aria-label="上传房源文件" type="file" accept=".xlsx,.csv,.xls" @change="upload" />
          </label><p class="mt-4 text-sm text-slate-500">只选择业主电话列。CSV / XLS 转换后的样式可能与原文件不同，XLS 需要服务器安装转换组件。</p>
        </n-card>
        <template v-else-if="task">
          <div class="my-4 flex flex-wrap items-center justify-between gap-3"><div><span class="font-semibold">{{ task.name }}</span> <n-tag :bordered="false">{{ states[task.state] }}</n-tag> <n-tag type="info" :bordered="false">{{ task.providerName }}</n-tag><div class="mt-1 text-xs text-slate-400">{{ task.id }} · 保存至 {{ dateTime(task.expiresAt) }}<span v-if="task.sourceReportId"> · 来源报告 #{{ task.sourceReportId }}</span></div></div><n-button @click="newTask">新建检测</n-button></div>
          <n-alert v-if="task.reason" type="warning" class="mb-4">{{ task.reason }}</n-alert>
          <n-card v-if="editable && !task.expired" title="1. 确认工作表与业主电话列" class="mb-5">
            <n-form-item label="检测服务商"><n-select v-model:value="selectedProvider" :options="providerOptions" /></n-form-item>
            <n-alert v-if="selectedProviderSettings" :type="selectedProviderSettings.available ? 'info' : 'warning'" class="mb-4"><strong>{{ selectedProviderSettings.providerName }}</strong>：{{ selectedProviderSettings.transmission }}，<span v-if="selectedProviderSettings.billingMode === 'AMOUNT'">单价 {{ money(selectedProviderSettings.unitCents || 0) }}/次</span><span v-else>按次消耗，本地可用 {{ selectedProviderSettings.availableCount }} 次</span>。<span v-if="selectedProviderSettings.safeReason">{{ selectedProviderSettings.safeReason }}</span></n-alert>
            <div class="grid gap-x-4 md:grid-cols-4">
              <n-form-item label="工作表"><n-select v-model:value="sheet" :options="(task.preview.sheets || []).map(s => ({ label: s.name + (s.hidden ? '（隐藏）' : ''), value: s.name }))" @update:value="run(async () => { await sourcePreview(); endRow = source?.rows || 2; })" /></n-form-item>
              <n-form-item label="标题行"><n-input-number v-model:value="headerRow" :min="1" :max="100" :show-button="false" @blur="run(() => sourcePreview())" /></n-form-item>
              <n-form-item label="起始数据行"><n-input-number v-model:value="startRow" :min="headerRow+1" :show-button="false" /></n-form-item>
              <n-form-item label="结束数据行"><n-input-number v-model:value="endRow" :min="startRow" :show-button="false" /></n-form-item>
            </div>
            <n-form-item label="业主电话列（可多选，按列位置区分同名字段）"><n-select v-model:value="columns" multiple :options="columnOptions" placeholder="选择业主电话列；普通“电话”字段需手动确认" /></n-form-item>
            <div v-if="source" class="mb-4 overflow-x-auto rounded border border-slate-200"><table class="w-full text-left text-xs"><tbody><tr v-for="(row, i) in source.preview" :key="i" :class="i === 0 ? 'bg-slate-100 font-semibold' : 'border-t border-slate-100'"><td class="whitespace-nowrap px-3 py-2 text-slate-400">{{ headerRow+i }}</td><td v-for="(cell,c) in row" :key="c" class="max-w-72 whitespace-nowrap px-3 py-2">{{ cell }}</td></tr></tbody></table></div>
            <p class="mb-4 text-sm text-slate-500">检测所选范围内全部行，包括隐藏行、筛选隐藏行和内部空行。电话默认脱敏，原始值保留在导出文件中。分类表只包含所选范围，原文件其他工作表不导出；公式输出缓存值，无缓存时输出公式文本。</p>
            <n-alert v-if="headers.includes('号码状态')" type="info" class="mb-3">原有“号码状态”列将保留并改名为“号码状态（原文件）”，本次状态追加到最后一列。</n-alert>
            <n-button type="primary" :disabled="!columns.length" @click="precheck">{{ task.state === 'ready' ? '重新预检并更新额度' : '开始免费预检' }}</n-button>
          </n-card>
          <template v-if="task.state !== 'draft' && !task.expired">
            <n-card title="2. 检测进度与额度" class="mb-5">
              <div class="mb-4 grid gap-4 sm:grid-cols-4"><div><div class="text-sm text-slate-500">数据行</div><div class="text-2xl font-semibold">{{ task.preview.rows }}</div></div><div><div class="text-sm text-slate-500">去重有效号码</div><div class="text-2xl font-semibold">{{ task.preview.unique }}</div></div><div><div class="text-sm text-slate-500">减少重复查询</div><div class="text-2xl font-semibold">{{ task.preview.duplicates }}</div></div><div><div class="text-sm text-slate-500">{{ task.billingMode === 'COUNT' ? '首次检测预计次数' : '基础预计费用' }}</div><div class="text-2xl font-semibold">{{ task.billingMode === 'COUNT' ? `${task.preview.unique || 0} 次` : money((task.preview.unique || 0)*task.unitCents) }}</div></div></div>
              <n-space class="mb-4"><n-tag v-for="(count,key) in task.preview.local" :key="key">{{ labels[key] }} {{ count }} 个位置</n-tag></n-space>
              <n-space class="mb-3"><n-tag v-for="(count,key) in task.counts" :key="key">{{ labels[key] }} {{ count }} 个去重号码</n-tag></n-space>
              <n-progress type="line" :percentage="progress" :show-indicator="true" />
              <div class="my-3 flex flex-wrap gap-3 text-sm text-slate-500"><span>已回填 {{ task.completedRows }} / {{ task.preview.rows }} 行</span><span>待检测 {{ task.counts.PENDING || 0 }}</span><span>检测中 {{ task.counts.RUNNING || 0 }}</span><span>已确认消耗 {{ task.billingMode === 'COUNT' ? task.countUsage.confirmed : (task.billing.billed || 0) }} 次</span><span>待确认占用 {{ task.billingMode === 'COUNT' ? task.countUsage.uncertain : (task.billing.uncertain || 0) }} 次</span><span v-if="task.billingMode === 'COUNT'">在途预留 {{ task.countUsage.reserved }} 次</span><span>重试 {{ task.billing.retries || 0 }} 次</span><span v-if="task.billingMode === 'COUNT'">任务已占用 {{ task.countUsage.occupied }} / 有效上限 {{ task.effectiveTaskLimitCount }} 次</span><span v-else>已占用 {{ money(task.usedCents) }} / 上限 {{ money(task.budgetCents) }}</span></div>
              <n-alert v-if="task.state === 'ready' && selectionDirty" type="info" class="mb-3">选择已改变，请重新预检后开始检测。</n-alert>
              <n-space>
                <n-button v-if="task.state === 'ready'" type="primary" :disabled="selectionDirty || !taskProviderSettings?.available" @click="askAction('start')">开始检测</n-button>
                <n-button v-if="task.state === 'paused' && (task.counts.PENDING || 0)" type="primary" :disabled="!taskProviderSettings?.available" @click="askAction('resume')">继续未提交号码</n-button>
                <n-button v-if="['queued','running'].includes(task.state)" @click="askAction('pause')">暂停</n-button>
                <n-button v-if="['queued','running','paused','pausing','ready'].includes(task.state)" @click="askAction('cancel')">取消任务</n-button>
                <n-button v-if="(task.counts.FAILED || 0) && (['failed','partial'].includes(task.state) || (task.state === 'paused' && !task.counts.PENDING))"
                  :disabled="!taskProviderSettings?.available" @click="askAction('retry')">重试失败项</n-button>
                <n-button v-if="['completed','partial','failed','cancelled'].includes(task.state)" @click="recheck">新建复检轮次</n-button>
              </n-space>
            </n-card>
            <n-card title="3. 号码检测结果">
              <p class="mb-3 text-sm text-slate-500">下载一个 Excel，依次包含原房源表、号码异常、号码正常三个工作表，末列均为“号码状态”。忽略未填写的电话；至少有一个已填写号码，且已填写号码全部正常才归入正常表。电话全部未填写、未知、失败及未完成等情况归入异常表等待复核。页面筛选不影响导出范围。</p>
              <div class="mb-4 flex flex-wrap justify-between gap-3"><n-select v-model:value="filter" class="!w-56" :options="[{label:'全部状态', value:''}, ...Object.entries(labels).map(([value,label]) => ({value,label}))]" /><n-space><n-button @click="exportFile()">{{ ['completed','partial','failed','cancelled'].includes(task.state) ? '下载 Excel（三个工作表）' : '下载进度 Excel（三个工作表）' }}</n-button></n-space></div>
              <n-alert v-if="rowsQuery.error.value" type="error">{{ rowsQuery.error.value.message }}</n-alert>
              <n-data-table :columns="resultColumns" :data="rowsQuery.data.value?.items || []" :loading="rowsQuery.isFetching.value" :scroll-x="(task.headers.length*180)+390" :max-height="520" :row-key="(row: RowView) => row.row" />
              <div class="mt-4 flex flex-wrap justify-between gap-3 text-sm text-slate-500"><span>命中 {{ rowsQuery.data.value?.total || 0 }} 行 · 同一行可命中多种号码状态，点击状态查看逐号码详情</span><n-pagination v-model:page="page" :page-count="Math.max(1, Math.ceil((rowsQuery.data.value?.total || 0)/50))" /></div>
            </n-card>
            <n-card title="历史结果快照与操作记录" class="mt-5">
              <n-space vertical><a v-for="artifact in task.artifacts" :key="artifact.id" :href="artifact.downloadUrl" class="text-tsinghua underline">{{ artifact.name }}</a></n-space>
              <div class="mt-3 text-sm text-slate-500"><span v-if="task.startedAt">开始 {{ dateTime(task.startedAt) }}</span><span v-if="task.completedAt"> · 结束 {{ dateTime(task.completedAt) }}</span></div>
              <details class="mt-3 text-sm"><summary class="cursor-pointer text-slate-500">操作记录</summary><p v-for="(entry,i) in task.events" :key="i" class="mt-2">{{ dateTime(entry.time) }} · {{ entry.action }} · 用户 {{ entry.actor }}</p></details>
            </n-card>
          </template>
        </template>
        <n-spin v-else-if="taskQuery.isPending.value" />
      </n-spin>
    </n-tab-pane>
    <n-tab-pane name="history" tab="检测记录"><div class="flex gap-4"><n-form-item label="按服务商筛选"><n-select v-model:value="historyProvider" class="!w-48" :options="[{label:'全部服务商',value:null}, ...providerOptions.map(item => ({label:item.label.split(' · ')[0],value:item.value}))]" /></n-form-item><n-form-item v-if="authState.user?.role === 'admin'" label="按用户 ID 筛选"><n-input-number v-model:value="ownerId" :min="1" placeholder="全部用户" clearable /></n-form-item></div><n-alert v-if="historyQuery.error.value" type="error">{{ historyQuery.error.value.message }}</n-alert><n-data-table :columns="historyColumns" :data="historyQuery.data.value?.items || []" :loading="historyQuery.isFetching.value" :scroll-x="1000" class="my-4" /><n-pagination v-model:page="historyPage" :page-count="Math.max(1, Math.ceil((historyQuery.data.value?.total || 0)/20))" /></n-tab-pane>
  </n-tabs>
  <n-modal v-if="route.path === '/phone-detection'" :show="!!pendingAction" preset="card" title="确认检测操作" class="!w-[min(560px,95vw)]" @update:show="value => { if (!value) pendingAction = ''; }">
    <template v-if="['start','resume','retry'].includes(pendingAction)"><p v-if="task?.billingMode === 'AMOUNT'" class="mb-4">将向{{ task.providerName }}提交 {{ outstanding }} 个去重号码，预计费用 {{ money(extraCost) }}。重试可能产生额外费用。</p><template v-else><p class="mb-3">将向秒达云提交 {{ outstanding }} 个去重后的明文手机号码，预计新增占用 {{ outstanding }} 次。除号码及接口鉴权参数外，不发送姓名、地址或整张表格。</p><div class="mb-4 rounded bg-slate-50 p-3 text-sm text-slate-600"><div>任务已占用 {{ task?.countUsage.occupied || 0 }} 次 · 单任务有效上限 {{ task?.effectiveTaskLimitCount || 0 }} 次</div><div>本地当前可用 {{ taskProviderSettings?.availableCount || 0 }} 次<span v-if="taskProviderSettings?.lastCalibratedAt"> · 最近校准 {{ dateTime(taskProviderSettings.lastCalibratedAt) }}</span></div></div><n-alert type="warning" class="mb-4">免费额度和套餐额度均按次数消耗。超时或响应异常时，原请求可能已经消耗次数；手动重试可能再次消耗。</n-alert></template><n-form-item v-if="task?.billingMode === 'AMOUNT'" label="任务累计费用上限（元，含已占用额度）"><n-input-number v-model:value="budgetYuan" :min="0" :precision="2" /></n-form-item><p class="text-sm text-slate-500">服务商在任务开始后不可更换；已确认、在途及可能消耗的请求均占用额度。</p></template>
    <p v-else>将停止提交新请求；已发出的请求仍会保存结果，并可能消耗额度。未提交号码保留为“待检测”。</p>
    <n-alert v-if="error" type="error" class="mt-3">{{ error }}</n-alert><template #footer><n-space justify="end"><n-button @click="pendingAction = ''">返回</n-button><n-button type="primary" :loading="busy" @click="executeAction">确认{{ pendingAction === 'start' ? '开始检测' : '操作' }}</n-button></n-space></template>
  </n-modal>
  <n-modal v-if="route.path === '/phone-detection'" v-model:show="adminModal" preset="card" title="服务商与额度设置" class="!w-[min(820px,95vw)]">
    <p class="mb-5 text-sm text-slate-500">阿里云按人民币金额管理；秒达云按次数管理。本地次数来自人工核对，不是供应商实时余额。凭据不会返回页面。</p>
    <n-card v-for="item in providerDrafts" :key="item.provider" :title="item.providerName" size="small" class="mb-4"><div class="mb-3 flex justify-between"><n-checkbox v-model:checked="item.enabled">启用新任务</n-checkbox><n-tag>{{ item.providerState }}</n-tag></div><div v-if="item.billingMode === 'AMOUNT'" class="grid gap-x-4 md:grid-cols-2"><n-form-item label="每次查询单价（元）"><n-input-number v-model:value="item.unitYuan" :min="0" :precision="2" /></n-form-item><n-form-item label="累计额度上限（元）"><n-input-number v-model:value="item.accountYuan" :min="item.usedCents/100" :precision="2" /></n-form-item><n-form-item label="单任务费用上限（元）"><n-input-number v-model:value="item.taskYuan" :min="0" :precision="2" /></n-form-item><n-form-item label="每秒最多查询数"><n-input-number v-model:value="item.qps" :min="1" :max="300" /></n-form-item></div><template v-else><div class="mb-3 grid gap-2 rounded bg-slate-50 p-3 text-sm md:grid-cols-4"><div>本地可用<br><strong>{{ item.availableCount }} 次</strong></div><div>已确认消耗<br><strong>{{ item.confirmedCount }} 次</strong></div><div>在途预留<br><strong>{{ item.reservedCount }} 次</strong></div><div>待确认占用<br><strong>{{ item.uncertainCount }} 次</strong></div></div><div class="grid gap-x-4 md:grid-cols-2"><n-form-item label="单任务次数上限"><n-input-number v-model:value="item.taskLimitCount" :min="1" :max="100000000" :precision="0" /></n-form-item><n-form-item label="每秒最多查询数"><n-input-number v-model:value="item.qps" :min="1" :max="300" :precision="0" /></n-form-item></div><n-form-item label="接口核验证据说明（不含密钥或号码）"><n-input v-model:value="verificationEvidence" placeholder="核对应用、地址、凭据版本和既有脱敏证据" /></n-form-item><n-space class="mb-4"><n-button :disabled="!verificationEvidence.trim()" @click="verifyCountProvider(item)">记录接口核验</n-button><n-button @click="openLedger(item)">查看脱敏次数账本</n-button></n-space><div class="rounded border border-slate-200 p-3"><div class="mb-3 font-medium">初始化 / 校准次数</div><template v-if="!item.calibrating"><n-input v-model:value="calibrationReason" class="mb-3" placeholder="校准原因" /><n-button type="warning" @click="startCalibration(item)">进入校准模式</n-button></template><template v-else><n-alert type="warning" class="mb-3">校准中，秒达云不会发送新请求。只有在途和待确认均为 0 时才能提交绝对余额。</n-alert><div class="grid gap-x-4 md:grid-cols-2"><n-form-item label="供应商当前剩余次数"><n-input-number v-model:value="calibrationBalance" :min="0" :max="100000000" :precision="0" /></n-form-item><n-form-item label="脱敏证据说明"><n-input v-model:value="calibrationEvidence" placeholder="人工核对秒达云后台的时间和依据" /></n-form-item></div><n-space><n-button type="primary" :disabled="calibrationBalance === null || !calibrationEvidence.trim()" @click="completeCalibration(item)">确认校准</n-button><n-button @click="cancelCalibration(item)">取消校准</n-button></n-space></template></div></template></n-card>
    <n-form-item label="新任务文件保存天数"><n-input-number v-model:value="retention" :min="1" :max="365" /></n-form-item><n-alert v-if="error" type="error">{{ error }}</n-alert><template #footer><n-button type="primary" :loading="busy" @click="saveConfig">保存设置</n-button></template>
  </n-modal>
  <n-modal v-if="route.path === '/phone-detection'" v-model:show="ledgerModal" preset="card" title="秒达云脱敏次数账本" class="!w-[min(1000px,95vw)]"><div class="max-h-[65vh] overflow-auto"><table class="w-full text-left text-sm"><thead><tr class="border-b"><th class="p-2">时间</th><th>事件</th><th>变化</th><th>余额构成</th><th>原因/证据</th><th>操作</th></tr></thead><tbody><tr v-for="row in ledgerRows" :key="row.id" class="border-b align-top"><td class="p-2 whitespace-nowrap">{{ dateTime(row.createdAt) }}</td><td>{{ row.eventType }}<div class="text-xs text-slate-400">{{ row.attemptId || row.taskId || '—' }}</div></td><td>可用 {{ row.deltaAvailable >= 0 ? '+' : '' }}{{ row.deltaAvailable }}<br>确认 {{ row.deltaConfirmed >= 0 ? '+' : '' }}{{ row.deltaConfirmed }} / 在途 {{ row.deltaReserved >= 0 ? '+' : '' }}{{ row.deltaReserved }} / 待确认 {{ row.deltaUncertain >= 0 ? '+' : '' }}{{ row.deltaUncertain }}</td><td>可用 {{ row.availableAfter }}<br>确认 {{ row.confirmedAfter }} / 在途 {{ row.reservedAfter }} / 待确认 {{ row.uncertainAfter }}</td><td>{{ row.reason || '—' }}<div class="text-xs text-slate-400">{{ row.evidence }}</div></td><td><n-space v-if="canSettleLedger(row)" vertical><n-button size="tiny" @click="settleLedger(row, true)">确认已消耗</n-button><n-button size="tiny" @click="settleLedger(row, false)">确认未消耗</n-button></n-space></td></tr></tbody></table></div></n-modal>
  <n-modal v-if="route.path === '/phone-detection'" :show="!!rowDetail" preset="card" title="逐号码检测详情" class="!w-[min(700px,95vw)]" @update:show="value => { if (!value) rowDetail = undefined; }"><div v-for="number in rowDetail?.numbers" :key="`${number.column}-${number.ordinal}`" class="border-b border-slate-100 py-3"><div>{{ columnLetter(number.column) }} · {{ task?.headers[number.column-1] }} #{{ number.ordinal }} · {{ number.phone || '空白' }} <n-tag :type="number.status === 'NOT_EXIST' ? 'error' : ['SHUTDOWN','POWER_OFF','SUSPECTED_POWER_OFF','SILENT','RISK','SUSPECTED_EMPTY'].includes(number.status) ? 'warning' : number.status === 'NORMAL' ? 'success' : 'default'">{{ labels[number.status] }}</n-tag></div><p class="mt-2 text-sm text-slate-500">{{ number.providerName }}<span v-if="number.providerCode"> · 业务码 {{ number.providerCode }}</span> · {{ number.reason || '—' }}<span v-if="number.detectedAt"> · {{ dateTime(number.detectedAt) }}</span></p></div></n-modal>
</template>
