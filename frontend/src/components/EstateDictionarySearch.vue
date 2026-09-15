<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from "vue";
import { NButton, NInput, useMessage } from "naive-ui";
import { api, type EstateReviewCandidate, type EstateReviewGroup } from "../api";

const props = defineProps<{ taskId: string; group: EstateReviewGroup }>();
const emit = defineEmits<{ candidateAdded: [group: EstateReviewGroup] }>();
const message = useMessage();
const open = ref(false);
const query = ref(props.group.raw);
const searchedQuery = ref("");
const results = ref<EstateReviewCandidate[]>([]);
const loading = ref(false);
const adding = ref("");
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const searched = ref(false);
const existing = computed(() => new Set(props.group.candidates.map((item) => item.id)));
let active = true;
onBeforeUnmount(() => { active = false; });

async function search(nextPage = 1) {
  const text = (nextPage === 1 ? query.value : searchedQuery.value).trim();
  if (!text || loading.value) return;
  loading.value = true;
  try {
    const result = await api.searchEstateDictionary(props.taskId, props.group.key, text, nextPage);
    if (!active) return;
    results.value = result.items;
    total.value = result.total;
    page.value = result.page;
    pageSize.value = result.pageSize;
    searchedQuery.value = text;
    searched.value = true;
  } catch (error) {
    if (active) message.error(error instanceof Error ? error.message : "搜索失败，请重试");
  } finally {
    loading.value = false;
  }
}

async function add(candidate: EstateReviewCandidate) {
  if (adding.value) return;
  adding.value = candidate.id;
  try {
    const result = await api.addEstateCandidate(props.taskId, props.group.key, candidate.id);
    if (!active) return;
    emit("candidateAdded", result.group);
    message.success(`已添加 ${candidate.outputName}，可在下方按栋座选择`);
  } catch (error) {
    if (active) message.error(error instanceof Error ? error.message : "添加失败，请重试");
  } finally {
    adding.value = "";
  }
}
</script>

<template>
  <div class="mb-4">
    <n-button secondary @click="open = !open">{{ open ? "收起字典搜索" : "搜索全部楼盘字典" }}</n-button>
    <section v-if="open" class="mt-3 rounded-lg border border-slate-200 p-4" aria-label="搜索全部楼盘字典">
      <form class="flex gap-2" @submit.prevent="search()">
        <n-input v-model:value="query" :maxlength="100" placeholder="输入楼盘名称、期名或别名" aria-label="楼盘搜索关键词" :disabled="loading" />
        <n-button attr-type="submit" type="primary" :loading="loading" :disabled="!query.trim()">搜索</n-button>
      </form>
      <p class="mt-2 text-xs text-slate-500">搜索全量字典，按当前栋座覆盖情况排序。添加后可逐栋选择。</p>
      <template v-if="searched">
        <p class="my-3 text-sm text-slate-500">“{{ searchedQuery }}”共 {{ total }} 个结果<span v-if="total">，第 {{ page }}/{{ Math.ceil(total / pageSize) }} 页</span></p>
        <p v-if="!total" class="text-sm text-slate-500">未找到相关楼盘，请尝试简称或别名。</p>
        <ul v-else class="divide-y divide-slate-100">
          <li v-for="candidate in results" :key="candidate.id" class="flex items-center justify-between gap-3 py-3">
            <div>
              <div class="font-medium">{{ candidate.outputName }}</div>
              <div class="text-xs text-slate-500">{{ candidate.district }} · {{ candidate.businessArea }} · 覆盖 {{ candidate.coverageCount }}/{{ group.buildingCount }} · 唯一 {{ candidate.uniqueCoverageCount }}</div>
            </div>
            <n-button size="small" :loading="adding === candidate.id" :disabled="existing.has(candidate.id) || !!adding || loading" @click="add(candidate)">{{ existing.has(candidate.id) ? "已在候选中" : "添加到候选" }}</n-button>
          </li>
        </ul>
        <div v-if="total > pageSize" class="mt-3 flex justify-end gap-2">
          <n-button size="small" :disabled="loading || page <= 1" @click="search(page - 1)">上一页</n-button>
          <n-button size="small" :disabled="loading || page * pageSize >= total" @click="search(page + 1)">下一页</n-button>
        </div>
      </template>
    </section>
  </div>
</template>
