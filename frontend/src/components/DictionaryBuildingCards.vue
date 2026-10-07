<script setup lang="ts">
import { computed, reactive, ref } from "vue";
import { NButton, NEmpty, NInput } from "naive-ui";
import type { DictionaryUnitRow } from "../api";
import { buildingCards, detailText, filterBuildingCards, unitText } from "../dictionary";

const props = defineProps<{ rows: DictionaryUnitRow[]; title: string }>();
const query = ref("");
const sourcesOpen = reactive<Record<string, boolean>>({});
const cards = computed(() => buildingCards(props.rows));
const visibleCards = computed(() => filterBuildingCards(cards.value, query.value));
</script>

<template>
  <section class="dictionary-building-panel" :aria-label="`${title}的栋座单元`">
    <div class="dictionary-building-toolbar">
      <div><strong>{{ title }}</strong><p>按来源栋座分组，单元 0 保留原值，空值显示未提供。</p></div>
      <n-input v-model:value="query" size="small" clearable placeholder="筛选栋座名称" class="dictionary-building-filter" />
    </div>
    <div v-if="cards.length" class="dictionary-building-count">显示 {{ visibleCards.length }} / {{ cards.length }} 组栋座资料</div>
    <div v-if="visibleCards.length" class="dictionary-building-grid">
      <article v-for="card in visibleCards" :key="card.building" class="dictionary-building-card">
        <header><h3>{{ card.building === '' ? '栋座未提供' : card.building }}</h3><span>{{ card.unitCount }} 个已提供单元</span></header>
        <div class="dictionary-unit-tags">
          <span v-for="unit in card.units" :key="unit.value" class="dictionary-unit-tag" :class="{ 'dictionary-unit-missing': unit.value === '' }" :title="`${unit.rawCount} 条来源${unit.value === '0' ? '；0 为来源原值' : ''}`">
            {{ unitText(unit.value) }}<small v-if="unit.value === '0'">原值</small>
          </span>
        </div>
        <footer><span>{{ card.rawCount }} 条来源<span v-if="card.duplicateCount"> · {{ card.duplicateCount }} 条额外重复</span></span><n-button size="tiny" quaternary @click="sourcesOpen[card.building] = !sourcesOpen[card.building]">{{ sourcesOpen[card.building] ? '收起来源' : '核对来源' }}</n-button></footer>
        <div v-if="sourcesOpen[card.building]" class="dictionary-building-sources">
          <div v-for="(row, index) in card.rows" :key="index" class="dictionary-building-source">
            <strong>{{ unitText(row.building) }} / {{ unitText(row.unit) }}</strong> · {{ row.rawCount }} 条来源
            <pre>{{ detailText(row.sourceFields) }}</pre>
          </div>
        </div>
      </article>
    </div>
    <n-empty v-else class="dictionary-building-empty" :description="cards.length ? '未找到此栋座，清空筛选可查看全部' : '未提供栋座单元资料'" />
  </section>
</template>

<style scoped>
.dictionary-building-panel { min-width: 0; color: #334155; }
.dictionary-building-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.dictionary-building-toolbar strong { font-size: 14px; color: #1e293b; }
.dictionary-building-toolbar p { margin-top: 4px; font-size: 12px; color: #64748b; }
.dictionary-building-filter { width: 220px; max-width: 100%; }
.dictionary-building-count { font-size: 12px; color: #64748b; margin: 8px 0 12px; }
.dictionary-building-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 250px), 1fr)); align-items: start; gap: 12px; max-height: min(480px, 60vh); overflow: auto; padding: 1px 4px 4px 1px; overscroll-behavior: contain; }
.dictionary-building-card { min-width: 0; padding: 14px; border: 1px solid #e2e8f0; border-radius: 10px; background: white; }
.dictionary-building-card header { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 6px; }
.dictionary-building-card h3 { font-size: 14px; font-weight: 600; color: #334155; overflow-wrap: anywhere; }
.dictionary-building-card header span { font-size: 11px; color: #64748b; }
.dictionary-unit-tags { display: flex; flex-wrap: wrap; gap: 6px; margin: 12px 0; }
.dictionary-unit-tag { display: inline-flex; align-items: center; gap: 4px; padding: 4px 9px; border: 1px solid #e9d5ff; border-radius: 6px; background: #faf5ff; color: #6510ad; font-size: 12px; overflow-wrap: anywhere; max-width: 100%; }
.dictionary-unit-tag small { color: #8b6ba8; font-size: 10px; }
.dictionary-unit-missing { background: #f8fafc; border-color: #e2e8f0; color: #64748b; }
.dictionary-building-card footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 4px; font-size: 11px; color: #64748b; }
.dictionary-building-sources { margin-top: 8px; border-top: 1px solid #e2e8f0; }
.dictionary-building-source { padding: 10px 0; font-size: 11px; border-bottom: 1px solid #f1f5f9; }
.dictionary-building-source pre { white-space: pre-wrap; overflow-wrap: anywhere; margin-top: 6px; color: #64748b; font-family: inherit; }
.dictionary-building-empty { padding: 24px 0; }
@media (max-width: 768px) { .dictionary-building-filter { width: 100%; } .dictionary-building-card { padding: 12px; } }
</style>
