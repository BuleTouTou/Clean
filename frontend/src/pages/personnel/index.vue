<script setup lang="ts">
import { onMounted,ref } from 'vue';
import { NAlert,NButton,NCard,NInput,NPagination,NSpin,NTag,useMessage } from 'naive-ui';
import PersonnelImport from '../../components/PersonnelImport.vue';
import { personnel,type PersonnelGroup,type Person } from '../../personnel';
import { formatBeijingTime } from '../../utils/datetime';
const message=useMessage();const detail=ref<PersonnelGroup>();const people=ref<Person[]>([]);const total=ref(0);const page=ref(1);const q=ref('');const busy=ref(false);const error=ref('');
async function search(nextPage=1){if(!detail.value)return;page.value=nextPage;busy.value=true;error.value='';try{const r=await personnel.staff(detail.value.id,q.value.trim(),detail.value.revision,page.value);people.value=r.items;total.value=r.total;}catch(e){error.value=(e as Error).message;}finally{busy.value=false;}}
async function load(){busy.value=true;error.value='';try{detail.value=await personnel.current();await search();}catch(e){error.value=(e as Error).message;}finally{busy.value=false;}}
async function saved(group:PersonnelGroup){detail.value=group;await search();message.success('花名册已更新，后续角色补全沿用本次保存的状态');}
onMounted(load);
</script>
<template>
<div class="mb-6"><h1 class="text-2xl font-semibold">人员资料</h1><p class="mt-2 text-sm text-slate-500">更新花名册并查看人员信息。花名册保存在云端；重新上传后更新，不上传则沿用最近一次保存的状态。数据清洗人工审核完成后，按角色人姓名匹配部门、工号和部门代码；未在册人员在角色完善步骤集中分配。</p></div>
<n-alert v-if="error" type="error" class="mb-4">{{ error }}</n-alert>
<n-spin :show="busy"><section v-if="detail">
 <PersonnelImport :key="detail.id" :group="detail" kind="roster" @saved="saved" />
 <n-card title="当前人员信息" class="mt-5">
  <p v-if="detail.files.roster" class="mb-3 text-sm text-slate-500">{{ detail.files.roster.name }} · 最近更新 {{ formatBeijingTime(detail.files.roster.at) }}</p>
  <p v-else class="mb-3 text-sm text-slate-500">尚未上传花名册</p>
  <div class="mb-4 flex flex-wrap gap-2"><n-tag>人员 {{ detail.counts.people || 0 }}</n-tag><n-tag v-if="detail.counts.duplicateNames" type="warning">同名不同身份 {{ detail.counts.duplicateNames }}</n-tag><n-tag v-if="detail.counts.missingIds" type="warning">缺工号 {{ detail.counts.missingIds }}</n-tag><n-tag v-if="detail.counts.missingDepartments" type="warning">缺部门 {{ detail.counts.missingDepartments }}</n-tag></div>
  <div class="mb-4 flex gap-3"><n-input v-model:value="q" placeholder="搜索姓名、工号或部门" class="!max-w-sm" @keyup.enter="search()" /><n-button :disabled="busy" @click="search()">查询</n-button><n-button :disabled="busy" @click="load">刷新当前名册</n-button></div>
  <div class="overflow-auto"><table class="w-full min-w-[500px] text-left text-sm"><thead class="text-slate-500"><tr><th class="py-2">姓名</th><th>工号</th><th>部门</th><th>部门代码</th></tr></thead><tbody><tr v-for="person in people" :key="person.key" class="border-t"><td class="py-3">{{ person.name }}</td><td>{{ person.id || '缺失' }}</td><td>{{ person.dept || '缺失' }}</td><td>{{ detail.data?.departments[person.dept]?.join('、') || '待补充' }}</td></tr></tbody></table><p v-if="!people.length" class="py-6 text-center text-slate-500">{{ q?'未找到匹配人员':'暂无人员信息，请上传花名册' }}</p></div>
  <n-pagination v-if="total>20" class="mt-4" :page="page" :page-size="20" :item-count="total" :disabled="busy" @update:page="search" />
 </n-card>
</section></n-spin>
</template>
