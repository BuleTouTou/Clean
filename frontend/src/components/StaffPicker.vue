<script setup lang="ts">
import { computed,onMounted,ref,watch } from 'vue';
import { NAlert,NButton,NInput,NSelect } from 'naive-ui';
import { personnel,type Person } from '../personnel';
const props=defineProps<{ groupId:string; revision?:number|null; modelValue?:string|null; disabled?:boolean; requireDepartment?:boolean }>();
const emit=defineEmits<{ 'update:modelValue':[string|null]; selected:[Person|undefined] }>();
const q=ref('');const candidates=ref<Person[]>([]);const busy=ref(false);const error=ref('');const page=ref(1);const total=ref(0);let sequence=0;
const options=computed(()=>candidates.value.map(p=>({label:`${p.name} · ${p.id || '缺工号'} · ${p.dept || '缺部门'}`,value:p.key,disabled:!p.id || (!!props.requireDepartment && !p.dept)})));
async function search(more=false){const token=++sequence;busy.value=true;error.value='';const next=more?page.value+1:1;try{const r=await personnel.staff(props.groupId,q.value.trim(),props.revision,next);if(token!==sequence)return;candidates.value=more?[...candidates.value,...r.items]:r.items;total.value=r.total;page.value=next;}catch(e){if(token===sequence)error.value=(e as Error).message;}finally{if(token===sequence)busy.value=false;}}
function select(key:string|null){emit('update:modelValue',key);emit('selected',candidates.value.find(p=>p.key===key));}
onMounted(()=>search());watch(()=>[props.groupId,props.revision],()=>search());
</script>
<template>
<div class="space-y-2"><div class="flex gap-2"><n-input v-model:value="q" placeholder="查找姓名、工号或部门" :disabled="disabled" @keyup.enter="search()" /><n-button :loading="busy" :disabled="disabled" @click="search()">搜索</n-button></div><n-select :value="modelValue" :options="options" clearable :disabled="disabled || busy" placeholder="选择具体人员身份" @update:value="select" /><n-button v-if="candidates.length<total" size="tiny" :loading="busy" :disabled="disabled" @click="search(true)">加载更多人员</n-button><n-alert v-if="error" type="error">{{ error }}</n-alert></div>
</template>
