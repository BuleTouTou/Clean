<script setup lang="ts">
import { computed, h, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useQuery } from '@tanstack/vue-query';
import { NAlert, NButton, NCard, NDataTable, NFormItem, NInputNumber, NModal, NPagination, NProgress, NSelect, NSpace, NSpin, NTabPane, NTabs, NTag, useMessage } from 'naive-ui';
import type { DataTableColumns } from 'naive-ui';
import { authState } from '../../auth';
import { phoneApi, labels, states, money, dateTime, columnLetter, suggestedColumns } from '../../phone';
import type { TaskView, RowView, SheetPreview, ActionRequest } from '../../phone';

const route = useRoute(), router = useRouter(), message = useMessage();
const tab = ref('new'), busy = ref(false), error = ref('');
const id = computed(() => String(route.query.id || ''));
const settingsQuery = useQuery({ queryKey: ['phone-settings'], queryFn: phoneApi.settings, refetchInterval: 3000 });
const settings = computed(() => settingsQuery.data.value);
const taskQuery = useQuery({ queryKey: computed(() => ['phone-task', id.value]), queryFn: () => phoneApi.task(id.value), enabled: computed(() => !!id.value), refetchInterval: 3000 });
const task = computed(() => taskQuery.data.value);
const historyPage = ref(1), ownerId = ref<number | null>(null);
const historyQuery = useQuery({ queryKey: computed(() => ['phone-history', historyPage.value, ownerId.value]), queryFn: () => phoneApi.history(historyPage.value, ownerId.value || undefined), refetchInterval: 10000 });
const page = ref(1), filter = ref('');
const rowsQuery = useQuery({ queryKey: computed(() => ['phone-rows', id.value, page.value, filter.value]), queryFn: () => phoneApi.rows(id.value, page.value, filter.value), enabled: computed(() => !!task.value && task.value.state !== 'draft' && !task.value.expired), refetchInterval: computed(() => ['running','queued','pausing','cancelling'].includes(task.value?.state || '') ? 3000 : false) });
const sheet = ref(''), headerRow = ref(1), startRow = ref(2), endRow = ref(2), columns = ref<number[]>([]), source = ref<SheetPreview>();
const budgetYuan = ref(0), pendingAction = ref<ActionRequest['action'] | ''>('');
const adminModal = ref(false), unitYuan = ref(.05), accountYuan = ref(0), taskYuan = ref(2500), qps = ref(5), retention = ref(30);
const rowDetail = ref<RowView>();
let currentId = '', uploadKey = '', chosenFile: File | undefined;
const editable = computed(() => ['draft','ready'].includes(task.value?.state || ''));
const headers = computed(() => source.value?.preview[0] || []);
const columnOptions = computed(() => headers.value.map((label, i) => ({ label: `${columnLetter(i+1)} · ${label || '空表头'}`, value: i+1 })));
const selectionDirty = computed(() => !!task.value && (sheet.value !== task.value.sheet || headerRow.value !== task.value.headerRow || startRow.value !== task.value.startRow || endRow.value !== task.value.endRow || JSON.stringify([...columns.value].sort((a,b)=>a-b)) !== JSON.stringify(task.value.columns)));
const outstanding = computed(() => (task.value?.counts.PENDING || 0) + (pendingAction.value === 'retry' ? task.value?.counts.FAILED || 0 : 0));
const extraCost = computed(() => outstanding.value * (task.value?.unitCents || settings.value?.unitCents || 5));
const progress = computed(() => { const count = task.value?.preview.unique || 0; return count ? Math.round(100 * (count-(task.value?.counts.PENDING || 0)-(task.value?.counts.RUNNING || 0))/count) : 100; });

async function run(operation: () => Promise<unknown>) {
  if (busy.value) return;
  busy.value = true; error.value = '';
  try { await operation(); } catch (cause) { error.value = cause instanceof Error ? cause.message : '操作失败，请重试'; }
  finally { busy.value = false; }
}
async function refresh() { await Promise.all([taskQuery.refetch(), rowsQuery.refetch(), historyQuery.refetch(), settingsQuery.refetch()]); }
async function openTask(value: TaskView) { tab.value = 'new'; page.value = 1; filter.value = ''; await router.replace({ path: '/phone-detection', query: { id: value.id } }); }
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
watch(() => route.query.reportId, reportId => {
  if (!reportId || id.value) return;
  const report = Number(reportId);
  if (Number.isSafeInteger(report) && report > 0) void run(async () => openTask(await phoneApi.fromReport(report, `report-${report}-${crypto.randomUUID()}`)));
}, { immediate: true });

async function upload(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0];
  if (!file) return;
  if (file.size > 20*1024*1024) { error.value = '文件不能超过 20MB'; return; }
  if (file !== chosenFile) { uploadKey = crypto.randomUUID(); chosenFile = file; }
  await run(async () => openTask(await phoneApi.upload(file, uploadKey)));
}
async function recheck() { await run(async () => openTask(await phoneApi.clone(id.value, crypto.randomUUID()))); }
async function precheck() { await run(async () => { const checked = await phoneApi.select(id.value, { sheet: sheet.value, headerRow: headerRow.value, startRow: startRow.value, endRow: endRow.value, columns: columns.value }); endRow.value = checked.endRow; await refresh(); message.success('预检完成，尚未调用收费接口'); }); }
function askAction(action: ActionRequest['action']) {
  pendingAction.value = action;
  budgetYuan.value = ((task.value?.usedCents || 0) + extraCost.value) / 100;
}
async function executeAction() {
  if (!pendingAction.value) return;
  const action = pendingAction.value;
  await run(async () => { await phoneApi.action(id.value, { action, budgetCents: Math.round(budgetYuan.value*100) }); pendingAction.value = ''; await refresh(); });
}
async function exportFile() { await run(async () => { const artifact = await phoneApi.export(id.value); const a = document.createElement('a'); a.href = artifact.downloadUrl; a.download = artifact.name; a.click(); await taskQuery.refetch(); message.success('三工作表结果快照已生成'); }); }
function configure() {
  if (settings.value) { unitYuan.value = settings.value.unitCents/100; accountYuan.value = settings.value.limitCents/100; taskYuan.value = settings.value.taskLimitCents/100; qps.value = settings.value.qps; retention.value = settings.value.retentionDays; }
  adminModal.value = true;
}
async function saveConfig() { await run(async () => { await phoneApi.saveSettings({ unitCents: Math.round(unitYuan.value*100), limitCents: Math.round(accountYuan.value*100), taskLimitCents: Math.round(taskYuan.value*100), qps: qps.value, retentionDays: retention.value }); adminModal.value = false; await settingsQuery.refetch(); message.success('费用设置已保存'); }); }
const resultColumns = computed<DataTableColumns<RowView>>(() => [
  { title: '原始行', key: 'row', width: 90, fixed: 'left' },
  ...(task.value?.headers || []).map((name, index) => ({ title: `${columnLetter(index+1)} · ${name}`, key: `column-${index}`, width: 180, ellipsis: { tooltip: true }, render: (row: RowView) => row.cells[index] })),
  { title: '号码状态', key: 'label', width: 300, fixed: 'right', render: (row: RowView) => h(NButton, { text: true, type: row.numbers.some(n => n.status === 'NOT_EXIST') ? 'error' : row.numbers.some(n => ['SHUTDOWN','POWER_OFF','SUSPECTED_POWER_OFF'].includes(n.status)) ? 'warning' : row.numbers.every(n => n.status === 'NORMAL') ? 'success' : 'primary', style: 'white-space:normal;text-align:left;height:auto', onClick: () => { rowDetail.value = row; } }, { default: () => row.label }) },
]);
const historyColumns: DataTableColumns<TaskView> = [
  { title: '文件 / 检测任务', key: 'name', minWidth: 200, render: row => h(NButton, { text: true, type: 'primary', onClick: () => openTask(row) }, { default: () => row.name }) },
  { title: '状态', key: 'state', width: 110, render: row => states[row.state] || row.state },
  { title: '数据行 / 去重号码', key: 'counts', width: 170, render: row => `${row.preview.rows || 0} / ${row.preview.unique || 0}` },
  { title: '已占用额度', key: 'usedCents', width: 120, render: row => money(row.usedCents) },
  { title: '创建时间（北京）', key: 'createdAt', width: 190, render: row => dateTime(row.createdAt) },
  ...(authState.user?.role === 'admin' ? [{ title: '用户 ID', key: 'ownerId', width: 100 }] : []),
];
</script>

<template>
  <div class="mb-6 flex flex-wrap items-start justify-between gap-4">
    <div><div class="text-sm font-semibold text-tsinghua">房源数据质量</div><h1 class="mt-2 text-3xl font-bold">号码检测</h1><p class="mt-2 text-slate-500">批量查询业主号码状态，原表末列展示检测结果。</p></div>
    <n-button v-if="authState.user?.role === 'admin'" @click="configure">费用与额度设置</n-button>
  </div>
  <n-alert v-if="error || taskQuery.error.value || settingsQuery.error.value" type="error" class="mb-4">{{ error || taskQuery.error.value?.message || settingsQuery.error.value?.message }}</n-alert>
  <n-alert v-if="settings && (!settings.configured || !settings.credentialsReady)" type="warning" class="mb-4">{{ !settings.credentialsReady ? '阿里云凭据未配置。' : '' }}{{ !settings.configured ? '费用待配置，请管理员设置额度。' : '' }}上传与本地预检仍可使用。</n-alert>
  <div v-if="settings" class="mb-5 flex flex-wrap gap-4 text-sm text-slate-500"><span>服务：{{ settings.credentialsReady ? settings.providerState : '未配置' }}</span><span>单价 {{ money(settings.unitCents) }}/次</span><span>本模块剩余额度 {{ money(Math.max(0, settings.limitCents-settings.usedCents)) }}</span><span>默认保存 {{ settings.retentionDays }} 天</span></div>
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
          <div class="my-4 flex flex-wrap items-center justify-between gap-3"><div><span class="font-semibold">{{ task.name }}</span> <n-tag :bordered="false">{{ states[task.state] }}</n-tag><div class="mt-1 text-xs text-slate-400">{{ task.id }} · 保存至 {{ dateTime(task.expiresAt) }}<span v-if="task.sourceReportId"> · 来源报告 #{{ task.sourceReportId }}</span></div></div><n-button @click="router.replace('/phone-detection'); currentId = ''">新建检测</n-button></div>
          <n-alert v-if="task.reason" type="warning" class="mb-4">{{ task.reason }}</n-alert>
          <n-card v-if="editable && !task.expired" title="1. 确认工作表与业主电话列" class="mb-5">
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
            <n-button type="primary" :disabled="!columns.length" @click="precheck">{{ task.state === 'ready' ? '重新预检并更新费用' : '开始免费预检' }}</n-button>
          </n-card>
          <template v-if="task.state !== 'draft' && !task.expired">
            <n-card title="2. 检测进度与费用" class="mb-5">
              <div class="mb-4 grid gap-4 sm:grid-cols-4"><div><div class="text-sm text-slate-500">数据行</div><div class="text-2xl font-semibold">{{ task.preview.rows }}</div></div><div><div class="text-sm text-slate-500">去重有效号码</div><div class="text-2xl font-semibold">{{ task.preview.unique }}</div></div><div><div class="text-sm text-slate-500">减少重复查询</div><div class="text-2xl font-semibold">{{ task.preview.duplicates }}</div></div><div><div class="text-sm text-slate-500">基础预计费用</div><div class="text-2xl font-semibold">{{ money((task.preview.unique || 0)*task.unitCents) }}</div></div></div>
              <n-space class="mb-4"><n-tag v-for="(count,key) in task.preview.local" :key="key">{{ labels[key] }} {{ count }} 个位置</n-tag></n-space>
              <n-space class="mb-3"><n-tag v-for="(count,key) in task.counts" :key="key">{{ labels[key] }} {{ count }} 个去重号码</n-tag></n-space>
              <n-progress type="line" :percentage="progress" :show-indicator="true" />
              <div class="my-3 flex flex-wrap gap-3 text-sm text-slate-500"><span>已回填 {{ task.completedRows }} / {{ task.preview.rows }} 行</span><span>待检测 {{ task.counts.PENDING || 0 }}</span><span>检测中 {{ task.counts.RUNNING || 0 }}</span><span>确认计费 {{ task.billing.billed || 0 }} 次</span><span>结果未确认 {{ task.billing.uncertain || 0 }} 次</span><span>重试 {{ task.billing.retries || 0 }} 次</span><span>已占用 {{ money(task.usedCents) }} / 上限 {{ money(task.budgetCents) }}</span></div>
              <n-alert v-if="task.state === 'ready' && selectionDirty" type="info" class="mb-3">选择已改变，请重新预检后开始检测。</n-alert><n-space><n-button v-if="task.state === 'ready'" type="primary" :disabled="selectionDirty" @click="askAction('start')">开始检测</n-button><n-button v-if="task.state === 'paused'" type="primary" @click="askAction('resume')">继续未提交号码</n-button><n-button v-if="['queued','running'].includes(task.state)" @click="askAction('pause')">暂停</n-button><n-button v-if="['queued','running','paused','pausing','ready'].includes(task.state)" @click="askAction('cancel')">取消任务</n-button><n-button v-if="(task.counts.FAILED || 0) && ['failed','partial'].includes(task.state)" @click="askAction('retry')">重试失败项</n-button><n-button v-if="['completed','partial','failed','cancelled'].includes(task.state)" @click="recheck">新建复检轮次</n-button></n-space>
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
    <n-tab-pane name="history" tab="检测记录"><n-form-item v-if="authState.user?.role === 'admin'" label="按用户 ID 筛选"><n-input-number v-model:value="ownerId" :min="1" placeholder="全部用户" clearable /></n-form-item><n-alert v-if="historyQuery.error.value" type="error">{{ historyQuery.error.value.message }}</n-alert><n-data-table :columns="historyColumns" :data="historyQuery.data.value?.items || []" :loading="historyQuery.isFetching.value" :scroll-x="900" class="my-4" /><n-pagination v-model:page="historyPage" :page-count="Math.max(1, Math.ceil((historyQuery.data.value?.total || 0)/20))" /></n-tab-pane>
  </n-tabs>
  <n-modal :show="!!pendingAction" preset="card" title="确认检测操作" class="!w-[min(560px,95vw)]" @update:show="value => { if (!value) pendingAction = ''; }">
    <template v-if="['start','resume','retry'].includes(pendingAction)"><p class="mb-4">将向阿里云提交 {{ outstanding }} 个去重号码用于号码质量检测，本次预计费用 {{ money(extraCost) }}。重试可能产生额外费用；已确认及可能计费的请求均占用额度。</p><n-form-item label="任务累计费用上限（元，含已占用额度）"><n-input-number v-model:value="budgetYuan" :min="0" :precision="2" /></n-form-item><p class="text-sm text-slate-500">检测结果以检测时点为准。正常不保证接通或属于该业主。</p></template>
    <p v-else>将停止提交新请求；已发出的请求仍会保存结果，并可能计费。未提交号码保留为“待检测”。</p>
    <n-alert v-if="error" type="error" class="mt-3">{{ error }}</n-alert><template #footer><n-space justify="end"><n-button @click="pendingAction = ''">返回</n-button><n-button type="primary" :loading="busy" @click="executeAction">确认{{ pendingAction === 'start' ? '开始检测' : '操作' }}</n-button></n-space></template>
  </n-modal>
  <n-modal v-model:show="adminModal" preset="card" title="费用与额度设置" class="!w-[min(580px,95vw)]">
    <p class="mb-5 text-sm text-slate-500">额度为本模块所有用户、所有实例共用的累计金额上限，不代表阿里云账号余额。请以已购买服务资费填写；最终以阿里云账单为准。</p>
    <n-form-item label="每次查询单价（元）"><n-input-number v-model:value="unitYuan" :min=".01" :precision="2" /></n-form-item><n-form-item label="本模块账号累计额度上限（元）"><n-input-number v-model:value="accountYuan" :min="0" :precision="2" /></n-form-item><n-form-item label="单任务费用上限（元）"><n-input-number v-model:value="taskYuan" :min=".01" :precision="2" /></n-form-item><n-form-item label="账号每秒最多查询数"><n-input-number v-model:value="qps" :min="1" :max="300" /></n-form-item><n-form-item label="新任务文件保存天数"><n-input-number v-model:value="retention" :min="1" :max="365" /></n-form-item><n-alert v-if="error" type="error">{{ error }}</n-alert><template #footer><n-button type="primary" :loading="busy" @click="saveConfig">保存设置</n-button></template>
  </n-modal>
  <n-modal :show="!!rowDetail" preset="card" title="逐号码检测详情" class="!w-[min(700px,95vw)]" @update:show="value => { if (!value) rowDetail = undefined; }"><div v-for="number in rowDetail?.numbers" :key="`${number.column}-${number.ordinal}`" class="border-b border-slate-100 py-3"><div>{{ columnLetter(number.column) }} · {{ task?.headers[number.column-1] }} #{{ number.ordinal }} · {{ number.phone || '空白' }} <n-tag :type="number.status === 'NOT_EXIST' ? 'error' : ['SHUTDOWN','POWER_OFF','SUSPECTED_POWER_OFF'].includes(number.status) ? 'warning' : number.status === 'NORMAL' ? 'success' : 'default'">{{ labels[number.status] }}</n-tag></div><p class="mt-2 text-sm text-slate-500">{{ number.reason || '—' }}<span v-if="number.detectedAt"> · {{ dateTime(number.detectedAt) }}</span></p></div></n-modal>
</template>
