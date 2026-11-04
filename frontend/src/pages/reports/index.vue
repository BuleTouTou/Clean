<script setup lang="ts">
import { computed, h, ref, watch } from "vue";
import { useQuery } from "@tanstack/vue-query";
import { useRouter } from "vue-router";
import {
  NButton,
  NCard,
  NDataTable,
  NEmpty,
  NInput,
  NModal,
  NPagination,
  NSelect,
  NSpace,
  NSpin,
  NTag,
  NCode,
  useMessage,
} from "naive-ui";
import { api, type BatchKind, type ReportItem } from "../../api";
import { authState } from "../../auth";
import { formatBeijingTime } from "../../utils/datetime";

const message = useMessage();
const router = useRouter();
const search = ref("");
const ownerSearch = ref("");
const reportPage = ref(1);
const reportPageSize = ref(10);
const reportKind = ref<BatchKind | undefined>();
const showRules = ref(false);
const selectedReport = ref<ReportItem | null>(null);

const reportQuery = useQuery({
  queryKey: computed(() => [
    "reports",
    reportPage.value,
    reportPageSize.value,
    reportKind.value,
    authState.user?.role === "admin" ? ownerSearch.value.trim() : "",
  ]),
  queryFn: () =>
    api.reports(
      reportPage.value,
      reportPageSize.value,
      reportKind.value,
      authState.user?.role === "admin" ? ownerSearch.value.trim() : undefined,
    ),
});

watch(ownerSearch, () => {
  reportPage.value = 1;
});

const filteredReports = computed(() => {
  const items = reportQuery.data.value?.items ?? [];
  const keyword = search.value.trim().toLowerCase();
  if (!keyword) return items;
  return items.filter(
    (item: ReportItem) =>
      item.original_name.toLowerCase().includes(keyword) ||
      item.task_id.toLowerCase().includes(keyword),
  );
});

function downloadUrl(row: ReportItem) {
  if (row.output_url || row.output_object_key || row.output_file) {
    return `/api/reports/${encodeURIComponent(String(row.id))}/download`;
  }
  return "";
}

function openReport(row: ReportItem) {
  const url = downloadUrl(row);
  if (url) window.open(url, "_blank");
  else message.info("该报告没有可下载的文件");
}

function openRules(row: ReportItem) {
  selectedReport.value = row;
  showRules.value = true;
}

function formatRules(row: ReportItem | null) {
  return JSON.stringify({ 清洗规则:row?.report?.["清洗规则"], 角色信息规则:row?.report?.["角色信息规则"], 角色信息统计:row?.report?.["角色信息统计"] }, null, 2);
}

function updatePageSize(value: number) {
  reportPageSize.value = value;
  reportPage.value = 1;
}

function updateReportKind(value: BatchKind | null) {
  reportKind.value = value ?? undefined;
  reportPage.value = 1;
}

const reportColumns = [
  {
    title: "任务",
    key: "task_id",
    render: (row: ReportItem) =>
      h("div", [
        h("div", { class: "font-medium" }, row.task_id),
        h("div", { class: "text-xs text-slate-400" }, row.original_name),
      ]),
  },
  ...(authState.user?.role === "admin"
    ? [{
        title: "所属用户",
        key: "owner",
        render: (row: ReportItem) => row.owner ? `${row.owner.name}（${row.owner.username}）` : "历史未归属",
      }]
    : []),
  {
    title: "类型",
    key: "kind",
    render: (row: ReportItem) =>
      h(
        NTag,
        { type: row.kind === "sale" ? "error" : "info", bordered: false },
        { default: () => (row.kind === "sale" ? "出售" : "出租") },
      ),
  },
  {
    title: "记录",
    key: "output_rows",
    render: (row: ReportItem) => `${row.output_rows} / ${row.input_rows}`,
  },
  {
    title: "阻断异常",
    key: "blocking_count",
    render: (row: ReportItem) =>
      h(
        NTag,
        { type: row.blocking_count ? "warning" : "success", bordered: false },
        { default: () => String(row.blocking_count) },
      ),
  },
  {
    title: "完成时间（北京时间）",
    key: "completed_at",
    render: (row: ReportItem) => formatBeijingTime(row.completed_at),
  },
  {
    title: "操作",
    key: "actions",
    render: (row: ReportItem) =>
      h(
        NSpace,
        { size: 8 },
        {
          default: () => [
            ...(row.report?.["角色核对文件"] ? [h(NButton,{size:"small",tertiary:true,tag:"a",href:`/api/reports/${row.id}/roles/download`,target:"_blank"},{default:()=>"角色核对表"})] : []),
            h(NButton, { size: "small", tertiary: true, onClick: () => router.push({ path: "/phone-detection", query: { reportId: row.id } }) }, { default: () => "检测业主号码" }),
            h(
              NButton,
              { size: "small", tertiary: true, onClick: () => openRules(row) },
              { default: () => "查看规则" },
            ),
            h(
              NButton,
              { size: "small", tertiary: true, onClick: () => openReport(row) },
              { default: () => "下载文件" },
            ),
          ],
        },
      ),
  },
];
</script>

<template>
  <div class="mb-8">
    <div>
      <div
        class="text-sm font-semibold uppercase tracking-widest text-tsinghua"
      >
        历史报告
      </div>
      <h1 class="mt-2 text-3xl font-bold text-slate-800">清洗任务记录</h1>
      <p class="mt-2 text-slate-500">
        所有已完成的导出任务都会在这里留下报告。
      </p>
    </div>
    <div class="mt-6 flex flex-nowrap items-center gap-3 overflow-x-auto">
      <n-input
        v-model:value="search"
        class="!w-72 shrink-0"
        clearable
        placeholder="搜索任务或文件名"
      />
      <n-input
        v-if="authState.user?.role === 'admin'"
        v-model:value="ownerSearch"
        class="!w-64 shrink-0"
        clearable
        placeholder="搜索用户账号或姓名"
      />
      <n-select
        :value="reportKind"
        clearable
        class="!w-28 shrink-0"
        placeholder="全部类型"
        :options="[
          { label: '出售', value: 'sale' },
          { label: '出租', value: 'rent' },
        ]"
        @update:value="updateReportKind"
      />
    </div>
  </div>

  <n-card class="shadow-sm">
    <n-spin :show="reportQuery.isLoading.value">
      <n-data-table
        :columns="reportColumns"
        :data="filteredReports"
        :bordered="false"
        :single-line="false"
      >
        <template #empty>
          <n-empty description="暂无历史报告" class="py-16" />
        </template>
      </n-data-table>
      <div class="mt-5 flex flex-wrap items-center justify-end gap-3">
        <n-select
          :value="reportPageSize"
          :style="{ width: '104px' }"
          size="small"
          :options="
            [10, 20, 30, 50].map((value) => ({ label: `${value}条/页`, value }))
          "
          @update:value="updatePageSize"
        />
        <n-pagination
          v-model:page="reportPage"
          :page-size="reportPageSize"
          :item-count="reportQuery.data.value?.total ?? 0"
        />
      </div>
    </n-spin>
  </n-card>

  <n-modal
    v-model:show="showRules"
    preset="card"
    title="清洗规则快照"
    style="width: min(960px, calc(100vw - 32px))"
  >
    <template v-if="selectedReport?.report?.['清洗规则']">
      <p class="mb-4 text-sm text-slate-500">
        以下内容是该任务导出时实际使用的规则快照，不会随当前规则变化而改变。
      </p>
      <n-code :code="formatRules(selectedReport)" language="json" word-wrap />
    </template>
    <n-empty
      v-else
      description="该历史报告没有保存清洗规则快照"
      class="py-12"
    />
  </n-modal>
</template>
