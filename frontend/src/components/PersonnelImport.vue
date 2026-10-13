<script setup lang="ts">
import { computed, ref } from 'vue';
import { NAlert,NButton,NCard,NInputNumber,NSelect } from 'naive-ui';
import { personnel,requestKeys,type PersonnelGroup,type PersonnelUpload } from '../personnel';
const props=defineProps<{ group: PersonnelGroup; kind: 'roster'|'departments' }>();
const emit=defineEmits<{ saved:[PersonnelGroup] }>();
const fileInput=ref<HTMLInputElement|null>(null);
const upload=ref<PersonnelUpload>(); const sheet=ref(''); const headerRow=ref(1); const mapping=ref<Record<string,string>>({});
const busy=ref(false); const error=ref(''); const getKey=requestKeys(); const ready=ref(false);
const title=computed(()=>props.kind==='roster'?'人员花名册':'部门代码表');
const actionLabel=computed(()=>`${props.group.files[props.kind]?'更新':'上传'}${props.kind==='roster'?'花名册':'部门代码表'}`);
const fields=computed(()=>props.kind==='roster' ? [{ key:'name',label:'姓名' },{ key:'id',label:'工号' },{ key:'dept',label:'部门（无层级列时使用）' },...Array.from({length:6},(_,i)=>({key:`level${i+1}`,label:`部门层级${i+1}（可选）`})),{key:'code',label:'部门代码（可选）'}] : [{key:'dept',label:'完整部门名称'},{key:'code',label:'部门代码'}]);
const headers=computed(()=>upload.value?.sheets.find(s=>s.name===sheet.value)?.headers ?? []);
const guesses:Record<string,string[]>={name:['员工','姓名','员工姓名'],id:['工号','员工工号'],dept:['部门','部门名称'],code:['部门代码'],...Object.fromEntries(['一','二','三','四','五','六'].map((n,i)=>[`level${i+1}`,['层级'+n]]))};
function suggest() { mapping.value={}; for (const f of fields.value) { const matches=headers.value.filter(h=>(guesses[f.key]??[]).includes(h)); if(matches.length===1) mapping.value[f.key]=matches[0]; } }
async function choose(event:Event) {
 const file=(event.target as HTMLInputElement).files?.[0]; if(!file)return;
 busy.value=true; error.value=''; ready.value=false;
 try { upload.value=await personnel.upload(props.kind,file); sheet.value=upload.value.sheets.find(s=>!s.hidden)?.name || upload.value.sheets[0]?.name || ''; headerRow.value=1; suggest(); ready.value=true; }
 catch(e) { error.value=(e as Error).message; }
 finally {busy.value=false; (event.target as HTMLInputElement).value='';}
}
async function inspect() { if(!upload.value)return; busy.value=true; error.value=''; ready.value=false; try { const next=await personnel.uploadInfo(upload.value.id,sheet.value,headerRow.value); upload.value={...next,sheets:upload.value.sheets.map(s=>next.sheets.find(n=>n.name===s.name)||s)}; suggest(); ready.value=true; }catch(e){error.value=(e as Error).message;}finally{busy.value=false;} }
async function save() {
 if(!upload.value || !ready.value)return; busy.value=true;error.value='';
 const body={uploadId:upload.value.id,revision:props.group.revision,sheet:sheet.value,headerRow:headerRow.value,mapping:mapping.value};
 try { const result=await personnel.commit(props.group.id,{...body,requestKey:getKey(body)}); emit('saved',result);upload.value=undefined; }
 catch(e){error.value=(e as Error).message;}finally{busy.value=false;}
}
</script>
<template>
<n-card :title="title" size="small">
 <p class="mb-3 text-xs text-slate-500">上传 XLSX 后选择工作表及表头。只使用姓名、工号、部门及代码。</p>
 <div class="rounded-xl border-2 border-dashed border-purple-200 bg-purple-50 p-5">
  <input ref="fileInput" type="file" accept=".xlsx" :aria-label="`上传${title}`" class="hidden" :disabled="busy" @change="choose">
  <n-button type="primary" size="large" :loading="busy" class="!font-semibold" @click="fileInput?.click()">
   <template #icon><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 16V4m-5 5 5-5 5 5M4 16v4h16v-4" stroke-linecap="round" stroke-linejoin="round" /></svg></template>
   {{ actionLabel }}
  </n-button>
  <p class="mt-3 text-sm text-purple-800">选择 XLSX 文件，确认字段后更新。未更新时继续使用当前资料。</p>
  <p v-if="group.files[kind]" class="mt-3 break-all rounded-lg bg-white px-3 py-2 text-sm text-slate-700">当前文件：<strong>{{ group.files[kind].name }}</strong></p>
 </div>
 <n-alert v-if="error" type="error" class="mt-3">{{ error }}<div class="mt-1">若提示版本更新，请回读资料组后核对；当前选择保留。</div></n-alert>
 <section v-if="upload" class="mt-3 space-y-3">
  <div class="text-sm">{{ upload.name }}</div>
  <label class="block text-sm">工作表<n-select v-model:value="sheet" :options="upload.sheets.map(s=>({label:s.name,value:s.name}))" :disabled="busy" @update:value="ready=false" /></label>
  <label class="block text-sm">表头行<n-input-number v-model:value="headerRow" :min="1" :max="200" :disabled="busy" @update:value="ready=false" /></label>
  <n-button size="small" :loading="busy" @click="inspect">读取所选表头</n-button>
  <label v-for="field in fields" :key="field.key" class="block text-sm">{{ field.label }}<n-select v-model:value="mapping[field.key]" clearable :options="headers.map(h=>({label:h,value:h}))" :disabled="busy || !ready" placeholder="选择来源列" /></label>
  <n-button type="primary" :loading="busy" :disabled="!ready" @click="save">确认字段并保存{{ title }}</n-button>
 </section>
</n-card>
</template>
