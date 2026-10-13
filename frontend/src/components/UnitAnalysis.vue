<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { NAlert, NButton, NCard, NSpin } from "naive-ui";
import { api, type UnitSummary } from "../api";
import { automaticUnitAnalysis } from "../unit-analysis";

const props = defineProps<{ taskId: string }>();
const emit = defineEmits<{ complete: [UnitSummary]; blocked: [boolean] }>();
const busy = ref(false);
const stage = ref("正在自动处理单元");
const error = ref("");
let controller: AbortController | undefined;
onBeforeUnmount(() => { controller?.abort(); emit("blocked", false); });

async function initialize() {
  if (busy.value) return;
  controller = new AbortController();
  const signal = controller.signal;
  busy.value = true; error.value = ""; emit("blocked", true);
  try {
    const summary = await automaticUnitAnalysis(api, props.taskId, (job) => {
      stage.value = `${job.stage || "正在自动处理单元"} ${job.completed || 0}/${job.total || 0}`;
    }, signal);
    if (!signal.aborted) emit("complete", summary);
  } catch (e) {
    if (!signal.aborted) error.value = e instanceof Error ? e.message : "自动处理单元失败，请重试";
  } finally {
    if (!signal.aborted) { busy.value = false; emit("blocked", false); }
  }
}
onMounted(initialize);
</script>

<template>
  <n-card title="自动处理单元" class="shadow-sm">
    <n-spin :show="busy" :description="stage">
      <p class="py-6 text-slate-500">系统按字典和整栋源单元数量自动处理，无需逐项确认。完成后可选择完善角色人或直接导出，无法确定的值保留异常原因。</p>
    </n-spin>
    <n-alert v-if="error" type="error" class="mt-4">{{ error }}</n-alert>
    <n-button v-if="error" class="mt-4" @click="initialize">重试自动处理</n-button>
  </n-card>
</template>
