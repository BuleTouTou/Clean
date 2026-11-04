<script setup lang="ts">
import { useRoute } from "vue-router";
import { computed,onMounted,ref,toRef } from 'vue';
import { NAlert,NButton,NCard,NCheckbox,NCollapse,NCollapseItem,NInput,NModal,NPagination,NSelect,NTag,useMessage } from 'naive-ui';
import RoleRules from './RoleRules.vue';
import PersonnelImport from './PersonnelImport.vue';
import StaffPicker from './StaffPicker.vue';
import { personnel,ruleLabel,type PersonnelGroup,type RoleAnalysis,type RoleGroup,type RolePosition } from '../personnel';
import { batchAssignmentRequests } from '../role-selection';
const route = useRoute();
const props=defineProps<{ taskId:string; drafts:Record<string,string|null> }>();const emit=defineEmits<{ done:[]; skip:[]; back:[]; busy:[boolean] }>();const message=useMessage();
const selected=ref<string|null>(null);const selectedDetail=ref<PersonnelGroup>();const result=ref<RoleAnalysis>();
const loading=ref(false);const error=ref('');const page=ref(1);const q=ref('');const showUploads=ref(false);
const roleFilter=ref<string[]>([]);
const roleOptions=['录入','维护','完备','价差','图片','视频','全景','钥匙'].map(role=>({label:`${role}人`,value:role}));
const drafts=toRef(props,'drafts');const persist=ref(true);const batchRequests=batchAssignmentRequests();
const selectedKeys=computed(()=>Object.keys(drafts.value));
const batchTarget=ref<string|null>(Object.values(drafts.value).find(v=>!!v) || null);
const pageSelected=computed(()=>!!result.value?.groups.length && result.value.groups.every(g=>g.key in drafts.value));
function selectGroup(key:string,checked:boolean){if(checked){if(!(key in drafts.value) && selectedKeys.value.length>=200){message.warning("每次最多选择200位人员");return;}drafts.value[key]=batchTarget.value;}else delete drafts.value[key];}
function selectPage(){for(const g of result.value?.groups || [])selectGroup(g.key,true);}
function clearSelection(){for(const key of selectedKeys.value)delete drafts.value[key];batchRequests.reset();}
function changeTarget(value:string|null){batchTarget.value=value;for(const key of selectedKeys.value)drafts.value[key]=value;}
const positions=ref<RolePosition[]>([]);const positionTotal=ref(0);const positionPage=ref(1);const selectedPositions=ref<RoleGroup>();const showPositions=ref(false);
const labels:Record<string,string>={unassignedNames:'待人工分配人员',manualNames:'需要处理的人员',codeGaps:'部门代码待补充的角色',complete:'资料完整',completed:'后台已补全角色',pending:'待核对角色',blank:'空角色',replaced:'替换角色位置',replacedNames:'替换原姓名',affectedHouses:'变更房源'};
function busy(value:boolean){loading.value=value;emit('busy',value);}
async function load(){result.value=await personnel.roles(props.taskId,q.value.trim(),true,page.value,roleFilter.value);if(result.value.groupId)selected.value=result.value.groupId;if(page.value>1 && !result.value.groups.length){page.value=1;result.value=await personnel.roles(props.taskId,q.value.trim(),true,1,roleFilter.value);}}
async function refresh(){busy(true);error.value='';batchRequests.reset();try{await load();if(result.value?.groupId){selectedDetail.value=await personnel.group(result.value.groupId);}else{selectedDetail.value=await personnel.current();selected.value=selectedDetail.value.id;}}catch(e){error.value=(e as Error).message;}finally{busy(false);}}
async function analyze(){busy(true);error.value='';batchRequests.reset();try{const chosen=await personnel.current();selected.value=chosen.id;selectedDetail.value=chosen;await personnel.analyze(props.taskId,chosen.id,chosen.revision);page.value=1;changeTarget(null);await load();message.success('已在后台匹配人员资料，仅展示需要处理的人员');}catch(e){error.value=(e as Error).message;}finally{busy(false);}}
async function saved(group:PersonnelGroup){selectedDetail.value=group;message.success('资料已保存，点击重新匹配最新花名册');}
async function search(){page.value=1;busy(true);error.value='';try{await load();}catch(e){error.value=(e as Error).message;}finally{busy(false);}}
async function changeRoles(value:string[]){roleFilter.value=value;await search();}
async function changePage(value:number){page.value=value;busy(true);try{await load();}catch(e){error.value=(e as Error).message;}finally{busy(false);}}
async function saveBatch(){
 if(!result.value?.revision || !batchTarget.value)return;
 busy(true);error.value='';
 try{
  const body=batchRequests.prepare(selectedKeys.value,batchTarget.value,result.value.analysisVersion,result.value.revision,persist.value);
  const saved=await personnel.replaceBatch(props.taskId,body);
  clearSelection();message.success(`已统一修改${saved.affectedNames}位原人员，应用至${saved.affectedHouses}套房源、${saved.affectedPositions}个角色位置`);
  await load();if(selected.value)selectedDetail.value=await personnel.group(selected.value);
 }catch(e){error.value=(e as Error).message;try{await load();}catch{/* Preserve selection and the submitted request for retry. */}}
 finally{busy(false);}
}
async function viewPositions(group?:RoleGroup,nextPage=1){if(group)selectedPositions.value=group;if(!selectedPositions.value)return;busy(true);error.value='';try{const r=await personnel.positions(props.taskId,selectedPositions.value.key,nextPage);positions.value=r.items;positionTotal.value=r.total;positionPage.value=nextPage;showPositions.value=true;}catch(e){error.value=(e as Error).message;}finally{busy(false);}}
const canContinue=computed(()=>!!result.value?.analysisVersion && !loading.value && !result.value.counts.unassignedNames && (!result.value.missingRoster || !(result.value.counts.complete+result.value.counts.pending)));
async function initialize(){busy(true);error.value='';try{await personnel.prepare(props.taskId);await load();if(result.value?.groupId){selected.value=result.value.groupId;selectedDetail.value=await personnel.group(result.value.groupId);}else{selectedDetail.value=await personnel.current();selected.value=selectedDetail.value.id;}if(result.value?.analysisVersion===0){const g=selectedDetail.value;await personnel.analyze(props.taskId,g.id,g.revision);await load();}}catch(e){error.value=(e as Error).message;}finally{busy(false);}}
onMounted(initialize);
</script>
<template>
<n-card title="角色人信息完善" class="shadow-sm">
 <p class="mb-4 text-sm text-slate-600">能匹配花名册的人员已在后台补齐信息，这里只展示需要修改或确认身份的人员。可按角色筛选、多选原姓名，统一替换为同一位在册人员。选中人员在本批次所有项目、所有角色中都会一起修改。</p>
 <div class="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-lg bg-purple-50 p-4"><p class="text-sm text-slate-600">角色人完善为可选步骤。跳过后保留原有角色信息，人员分配和花名册补全不写入本次导出。</p><n-button :disabled="loading" @click="emit('skip')">跳过角色人完善，直接导出</n-button></div>
 <n-alert v-if="error" type="error" class="mb-4">{{ error }}<div class="mt-1">已保留选择。可回读当前保存状态，版本变化时重新使用最新资料分析。</div></n-alert>
 <div class="flex flex-wrap items-center gap-3"><span v-if="selectedDetail" class="text-sm text-slate-600">花名册最近更新版本 {{ selectedDetail.revision }}</span><n-button :loading="loading" @click="analyze">重新匹配最新花名册</n-button><n-button :loading="loading" @click="refresh">刷新匹配结果</n-button><n-button :disabled="loading" @click="showUploads=!showUploads">补充部门代码表</n-button><a href="/personnel" target="_blank" class="text-sm text-purple-700" rel="noopener">上传或更新花名册</a></div>
 <div v-if="showUploads && selectedDetail" class="mt-5 grid gap-4 xl:grid-cols-2"><PersonnelImport :key="`${selectedDetail.id}-departments`" :group="selectedDetail" kind="departments" @saved="saved" /></div>
 <p v-if="showUploads && !selectedDetail" class="mt-3 text-sm text-slate-500">请先在人员资料页上传花名册，然后回读保存状态。</p>
 <n-collapse v-if="selectedDetail" class="mt-4"><n-collapse-item title="已保存的人员分配关系" name="rules"><RoleRules :group="selectedDetail" :disabled="loading" @saved="saved" /></n-collapse-item></n-collapse>
 <n-alert v-if="result?.missingRoster || result?.missingDepartments" type="warning" class="mt-4">{{ result?.missingRoster ? '尚未选择有效花名册。' : '' }}{{ result?.missingDepartments ? '缺少部门代码资料。' : '' }}请先补充所缺资料；缺少部门代码时保留已匹配的姓名、工号和部门，代码保留待补充。</n-alert>
 <n-alert v-if="result?.departmentGaps?.length && !result?.missingDepartments" type="warning" class="mt-4">以下部门的代码仍待补充：{{ result.departmentGaps.join("、") }}。已保留匹配的姓名、工号和部门，代码留空；补充部门代码表后可重新匹配。</n-alert>
 <div v-if="result" class="mt-4 flex flex-wrap gap-2"><n-tag v-for="(count,key) in result.counts" :key="key">{{ labels[key] || key }}：{{ count }}</n-tag><n-tag v-if="result.revision">当前任务花名册版本 {{ result.revision }}</n-tag></div>
 <div class="mt-5 flex flex-wrap items-center gap-3"><n-select :value="roleFilter" :options="roleOptions" multiple clearable :disabled="loading" placeholder="全部角色（可多选筛选）" aria-label="按角色筛选人员" class="!max-w-sm" @update:value="changeRoles" /><n-input v-model:value="q" placeholder="搜索需要处理的原姓名" class="!max-w-xs" @keyup.enter="search" /><n-button :loading="loading" @click="search">查询</n-button><n-checkbox v-model:checked="persist" :disabled="loading">记住人员分配关系，下次自动应用</n-checkbox></div>
 <div class="sticky top-0 z-10 mt-4 rounded-lg border border-purple-200 bg-purple-50 p-4">
  <p class="mb-3 text-sm font-medium text-purple-800">修改范围：所选人员在本批次所有项目、所有角色中统一修改。角色筛选只用于查找人员；切换筛选会保留已选人员。</p>
  <div class="flex flex-wrap items-center gap-3"><strong>已选 {{ selectedKeys.length }} 位人员</strong><n-button size="small" :disabled="loading || pageSelected || !result?.groups.length" @click="selectPage">选择本页人员</n-button><n-button size="small" :disabled="loading || !selectedKeys.length" @click="clearSelection">清空选择</n-button></div>
  <div v-if="selectedKeys.length" class="mt-3 flex flex-wrap gap-2"><n-tag v-for="key in selectedKeys" :key="key" closable :disabled="loading" @close="selectGroup(key,false)">{{ ruleLabel(key) }}</n-tag></div>
  <div v-if="selectedKeys.length && result?.groupId" class="mt-4 grid items-end gap-3 lg:grid-cols-[1fr_auto]"><div><p class="mb-2 text-sm font-medium">将所选人员统一替换为</p><StaffPicker :group-id="result.groupId" :revision="result.revision" :model-value="batchTarget" require-department :disabled="loading" @update:model-value="changeTarget" /></div><n-button type="primary" :disabled="loading || !batchTarget" @click="saveBatch">统一修改所选 {{ selectedKeys.length }} 位人员</n-button></div>
 </div>
 <section v-for="group in result?.groups" :key="group.key" class="mt-4 rounded-lg border border-slate-200 p-4">
  <div class="flex flex-wrap items-start justify-between gap-3"><div><n-checkbox :checked="group.key in drafts" :disabled="loading" :aria-label="`选择 ${ruleLabel(group.key)}`" @update:checked="selectGroup(group.key,$event)"><strong class="text-lg">{{ group.name }}</strong></n-checkbox><span v-if="group.sourceId" class="ml-2 text-sm text-slate-500">原工号 {{ group.sourceId }}</span><p class="mt-1 text-sm text-slate-500">{{ group.estateCount }}个项目 · {{ group.houseCount }}套房源 · {{ group.positions }}个角色位置 · {{ group.roles.join('、') }}</p><p v-if="group.target" class="mt-2 text-sm text-green-700">当前替换为 {{ group.target }}</p></div><n-button size="small" :disabled="loading" @click="viewPositions(group)">查看全部影响记录</n-button></div>
  <n-alert v-if="group.identityConflict" type="warning" class="mt-3">原姓名存在不同工号。本次选择仅应用于此身份分组，请核对其工号；无工号分组需要另行确认。</n-alert>
  <ul v-if="group.issues.length" class="mt-3 list-disc pl-5 text-sm text-amber-800"><li v-for="issue in group.issues" :key="issue">{{ issue }}</li></ul><p v-else class="mt-2 text-sm text-green-700">该组资料已完整。</p>
  <div class="mt-3 overflow-auto"><table class="w-full min-w-[650px] text-left text-xs"><thead class="text-slate-500"><tr><th class="py-2">房源 / 项目</th><th>角色</th><th>匹配姓名 / 工号 / 部门 / 部门代码</th><th>状态</th></tr></thead><tbody><tr v-for="r in group.records" :key="`${r.row}-${r.role}`" class="border-t"><td class="py-2">{{ r.houseId || `第${r.row}行` }} · {{ r.estate }}</td><td>{{ r.role }}</td><td>{{ [r.final.name,r.final.id,r.final.dept,r.final.code].map(v=>v??'待补充').join(' · ') }}</td><td>{{ r.status }}</td></tr></tbody></table></div>
 </section>
 <p v-if="result && !result.groups.length" class="py-8 text-center text-slate-500">{{ roleFilter.length || q.trim() ? '当前筛选下没有需要修改的人员，可切换角色或清空搜索。' : '当前没有需要修改的人员，已匹配的信息在后台补齐。' }}</p>
 <n-pagination v-if="result && result.total>20" :page="page" :page-size="20" :item-count="result.total" :disabled="loading" class="mt-4" @update:page="changePage" />
 <div class="mt-6 flex flex-wrap items-center justify-end gap-3"><span v-if="result?.counts.unassignedNames" class="text-sm text-amber-700">还有{{ result.counts.unassignedNames }}位人员需要人工分配或确认身份。</span><n-button :disabled="loading" @click="emit('back')">返回人工审核</n-button><n-button type="primary" :disabled="!canContinue" @click="emit('done')">确认角色信息并进入导出</n-button></div>
</n-card>
<n-modal v-if="route.path === '/'" v-model:show="showPositions" preset="card" :title="`${selectedPositions?.name || ''}的影响记录`" class="!w-[min(1000px,95vw)]"><div class="max-h-[60vh] overflow-auto"><div v-for="r in positions" :key="`${r.row}-${r.role}`" class="border-b py-3 text-sm"><strong>{{ r.houseId || `第${r.row}行` }} · {{ r.estate }} · {{ r.role }}人</strong><p class="mt-1">原值：{{ Object.values(r.original).join(' · ') }}<br>最终值：{{ Object.values(r.final).map(v=>v??'空白').join(' · ') }}</p><p class="mt-1 text-xs text-slate-500">{{ r.sheet }}第{{ r.row }}行 · {{ r.status }} · {{ r.issues.join('；') || r.method }}</p></div></div><n-pagination class="mt-4" :page="positionPage" :page-size="20" :item-count="positionTotal" :disabled="loading" @update:page="viewPositions(undefined,$event)" /></n-modal>
</template>
