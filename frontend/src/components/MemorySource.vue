<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { NAlert, NButton, NInput, NSelect, NSpace, NSwitch, useMessage } from "naive-ui";
import { memoryRequest, type MemoryGroup } from "../review-memory";
const enabled = defineModel<boolean>("enabled",{default:true});
const selected = defineModel<string>("group",{default:""});
const options = ref<MemoryGroup[]>([]), name = ref(""), error = ref("");
const message=useMessage();
async function load() { try { options.value=(await memoryRequest<{items:MemoryGroup[]}>("/groups")).items; if (!selected.value) selected.value=options.value[0]?.id || ""; error.value=""; } catch(e) { error.value=String(e); } }
async function create() { try { const g=await memoryRequest<MemoryGroup>("/groups",{name:name.value}); options.value.unshift(g);selected.value=g.id;name.value="";message.success("资料来源组已创建"); } catch(e) {message.error(String(e));} }
onMounted(load);
watch(selected,()=>error.value="");
</script>
<template><div class="mt-5 space-y-3">
  <n-space align="center"><n-switch v-model:value="enabled" />复用已确认结果（仅我的账号）</n-space>
  <template v-if="enabled"><p class="text-slate-500">同一批数据拆开的文件选择同一个资料来源组，已保存的楼盘、栋座、单元确认会自动记住。</p>
    <n-select v-model:value="selected" :options="options.map(g=>({label:g.name,value:g.id}))" placeholder="选择资料来源组" />
    <n-space><n-input v-model:value="name" maxlength="100" placeholder="新来源组名称，例如10月出售资料" /><n-button :disabled="!name.trim()" @click="create">新建来源组</n-button></n-space>
    <n-alert v-if="error" type="error">{{ error }} <n-button size="small" @click="load">重试</n-button></n-alert>
  </template>
</div></template>
