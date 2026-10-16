<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { NAlert, NButton, NCard, NInput, NSelect, NSpace, NTag, useMessage } from "naive-ui";
import { memoryRequest, type MemoryGroup, type MemoryRecord } from "../review-memory";
const groups=ref<MemoryGroup[]>([]), group=ref(""), items=ref<MemoryRecord[]>([]), revision=ref(0), q=ref(""), error=ref("");
const reports=ref<Array<{id:number;name:string;taskId:string}>>([]);
const reportId=ref(""), preview=ref<{items:MemoryRecord[];message:string;requiresReview:number}|null>(null);
const visible=computed(()=>items.value.filter(r=>JSON.stringify(r).toLocaleLowerCase().includes(q.value.toLocaleLowerCase())));
const message=useMessage();
async function load(){preview.value=null;try{const d=await memoryRequest<{items:MemoryRecord[];revision:number}>(`/groups/${group.value}`);items.value=d.items;revision.value=d.revision;error.value="";}catch(e){error.value=String(e);}}
async function disable(r:MemoryRecord){try{await memoryRequest(`/groups/${group.value}`,{revision:revision.value,id:r.id,disabled:!r.disabled},"PUT");await load();}catch(e){message.error(String(e));}}
async function history(){try{preview.value=await memoryRequest(`/history/${Number(reportId.value)}`);}catch(e){message.error(String(e));}}
async function publish(){try{await memoryRequest(`/groups/${group.value}/import`,{revision:revision.value,reportId:Number(reportId.value)});preview.value=null;await load();message.success("已导入，之后的新批次可以复用");}catch(e){message.error(String(e));}}
onMounted(async()=>{try{groups.value=(await memoryRequest<{items:MemoryGroup[]}>("/groups")).items;group.value=groups.value[0]?.id || "";if(group.value) await load();reports.value=(await memoryRequest<{items:typeof reports.value}>("/history")).items;}catch(e){error.value=String(e);}});
</script>
<template><div class="space-y-5"><h1 class="text-3xl font-bold">确认记忆</h1><p>每个栋座分别记住，批量保存时一起学习。更正错误时先停用原记忆，再在新批次保存正确结果；已开始的批次保留原快照。</p>
<n-alert v-if="error" type="error">{{error}}</n-alert>
<n-select v-model:value="group" :options="groups.map(g=>({label:g.name,value:g.id}))" placeholder="先在数据清洗页创建资料来源组" @update:value="load" />
<n-input v-model:value="q" placeholder="搜索小区、栋座、标准值或来源任务" />
<n-card v-for="r in visible" :key="r.id" :title="`${r.stage === 'estate' ? '楼盘' : r.stage === 'building' ? '栋座' : '单元'}：${r.raw} → ${r.stage === 'estate' ? r.estateName : r.value}`">
<n-space><n-tag :type="r.disabled?'default':'success'">{{r.disabled?'已停用':'已保存确认'}}</n-tag><n-tag v-if="r.mode==='custom' || r.mode==='manual'" type="warning">人工核实，字典可能未覆盖</n-tag></n-space>
<p>{{r.evidence}}</p><p class="text-slate-500">{{r.actor}} · {{r.confirmedAt}} · 来源任务 {{r.sourceTask}} · 稳定楼盘编号 {{r.estateId}}</p><n-button @click="disable(r)">{{r.disabled?'重新启用':'停用此记忆'}}</n-button></n-card>
<p v-if="group && !visible.length">当前来源组暂无匹配的确认记忆。</p>
<n-card v-if="group" title="从我的历史批次导入"><p>选择自己的历史批次后先预览。缺少稳定楼盘身份、原始值或人工依据的旧报告，需要在清洗时重新核对。</p><n-select v-model:value="reportId" filterable :options="reports.map(r=>({label:`${r.name} · ${r.taskId}`,value:String(r.id)}))" placeholder="选择我的近期出售批次" /><n-space class="mt-3"><n-button :disabled="!/^\d+$/.test(reportId)" @click="history">预览确认结果</n-button></n-space><n-alert v-if="preview" class="mt-3">{{preview.message}} · 可导入 {{preview.items.length}} 项，待核对 {{preview.requiresReview}} 项<p v-for="(r,i) in preview.items" :key="i">{{r.raw}} → {{r.value}} · {{r.evidence}}</p><n-button :disabled="!preview.items.length" @click="publish">确认导入当前来源组</n-button></n-alert></n-card></div></template>
