<script setup lang="ts">
import { ref } from 'vue';
import { NAlert,NButton,NInput,NSelect } from 'naive-ui';
import StaffPicker from './StaffPicker.vue';
import { personnel,requestKeys,ruleLabel,type PersonnelGroup } from '../personnel';
const props=defineProps<{group:PersonnelGroup;disabled:boolean}>();const emit=defineEmits<{saved:[PersonnelGroup]}>();
const original=ref('');const target=ref<string|null>(null);const stage=ref<'assignments'|'aliases'>('assignments');const loading=ref(false);const error=ref('');const key=requestKeys();
function edit(value:string,type:'assignments'|'aliases'){original.value=value;stage.value=type;target.value=null;}
async function save(value=original.value,type=stage.value,active=true){loading.value=true;error.value='';const body={original:value.trim(),stage:type,targetKey:target.value||'',active,revision:props.group.revision};try{emit('saved',await personnel.rule(props.group.id,{...body,requestKey:key(body)}));original.value='';target.value=null;}catch(e){error.value=(e as Error).message;}finally{loading.value=false;}}
</script>
<template>
<details class="mt-4 rounded-lg border border-slate-200 p-4"><summary class="cursor-pointer text-sm">管理已保存的替换关系</summary>
 <p class="my-3 text-xs text-slate-500">修改后，请使用最新资料重新分析整批记录。每个阶段执行一次；第一阶段按原姓名分配，第二阶段按分配后的姓名替换。</p>
 <n-alert v-if="error" type="error" class="mb-3">{{ error }}</n-alert>
 <div class="grid gap-3 lg:grid-cols-2"><n-select v-model:value="stage" :disabled="disabled || loading" :options="[{label:'原姓名分配',value:'assignments'},{label:'最终姓名替换',value:'aliases'}]" /><n-input v-model:value="original" :disabled="disabled || loading" placeholder="原姓名" /><StaffPicker :group-id="group.id" :revision="group.revision" v-model="target" :disabled="disabled || loading" /><n-button :disabled="disabled || loading || !original.trim() || !target" @click="save()">保存替换关系</n-button></div>
 <section v-for="type in (['assignments','aliases'] as const)" :key="type" class="mt-4 text-sm"><strong>{{ type==='assignments'?'原姓名分配':'最终姓名替换' }}</strong><div v-for="(rule,value) in group.data?.[type]" :key="value" class="mt-2 flex flex-wrap items-center gap-3"><span>{{ ruleLabel(String(value)) }} → {{ rule.name }} · {{ rule.id }} · {{ rule.dept }} {{ rule.active?'':'（已停用）' }}</span><n-button size="tiny" :disabled="disabled || loading" @click="edit(String(value),type)">修改</n-button><n-button v-if="rule.active" size="tiny" :disabled="disabled || loading" @click="save(String(value),type,false)">停用</n-button></div></section>
</details>
</template>
