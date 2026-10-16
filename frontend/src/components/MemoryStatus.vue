<script setup lang="ts">
import { onMounted, ref } from "vue";
import { NAlert, NButton, NCollapse, NCollapseItem } from "naive-ui";
import { memoryRequest, type MemorySnapshot } from "../review-memory";
const props=defineProps<{taskId:string}>();
const state=ref<MemorySnapshot|null>(null), error=ref("");
async function load() { try { state.value=await memoryRequest<MemorySnapshot>(`/tasks/${props.taskId}`); error.value=""; } catch(e) {error.value=String(e);} }
async function cancel() { try { await memoryRequest(`/tasks/${props.taskId}/cancel`,{});window.location.reload(); } catch(e) { error.value=String(e); } }
onMounted(load);
</script>
<template><div class="mb-4">
<n-alert v-if="state?.groupId" type="info">资料来源组：{{ state.groupName }} · 已复用 {{ state.used.length }} 项（{{ state.used.reduce((sum,r)=>sum+r.rowCount,0) }} 处字段行） · 待重新核对 {{ Object.keys(state.conflicts).length }} 项
<n-button text class="ml-3" @click="load">刷新统计</n-button><n-button text class="ml-3" @click="cancel">本批取消复用并重新检查</n-button>
<n-collapse v-if="state.used.length"><n-collapse-item title="查看已复用的确认和来源"><p v-for="r in state.used" :key="r.id">{{ r.raw }} → {{ r.stage === 'estate' ? r.estateName : r.value }} · {{ r.evidence }} · 来源任务 {{ r.sourceTask }} · {{ r.actor }} {{ r.confirmedAt }}</p></n-collapse-item></n-collapse>
</n-alert><n-alert v-if="error" type="error">{{ error }}</n-alert>
</div></template>
