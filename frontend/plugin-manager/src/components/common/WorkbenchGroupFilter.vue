<template>
  <div class="wb-group-filter">
    <!-- 多选：无外框底线页签 -->
    <el-checkbox-group
      v-if="selectionMode === 'multiple'"
      :model-value="selectedIds"
      size="small"
      class="wb-group-tabs"
      :class="{ 'wb-group-tabs--all-selected': allSelected }"
      :data-yui-guide-id="guideId"
      data-motion="move"
      @update:model-value="(v: string[]) => $emit('update:selectedIds', v)"
    >
      <el-checkbox-button
        v-for="choice in choices"
        :key="choice.id"
        :value="choice.id"
      >
        <el-icon v-if="choice.icon" class="wb-group-filter__icon"><component :is="choice.icon" /></el-icon>
        <span class="wb-group-filter__text">
          <span class="wb-group-filter__label nk-capbox">{{ choice.label }}</span>
          <span v-if="showCounts" class="wb-group-filter__count nk-capbox">(<span class="wb-group-filter__count-num">{{ counts.get(choice.id) ?? 0 }}</span>)</span>
        </span>
      </el-checkbox-button>
    </el-checkbox-group>

    <!-- 单选：无外框底线页签 -->
    <el-radio-group
      v-else
      :model-value="selectedIds[0] ?? ''"
      size="small"
      class="wb-group-tabs"
      :data-yui-guide-id="guideId"
      data-motion="move"
      @update:model-value="(v: string) => $emit('update:selectedIds', [v])"
    >
      <el-radio-button
        v-for="choice in choices"
        :key="choice.id"
        :value="choice.id"
      >
        <el-icon v-if="choice.icon" class="wb-group-filter__icon"><component :is="choice.icon" /></el-icon>
        <span class="wb-group-filter__text">
          <span class="wb-group-filter__label nk-capbox">{{ choice.label }}</span>
          <span v-if="showCounts" class="wb-group-filter__count nk-capbox">(<span class="wb-group-filter__count-num">{{ counts.get(choice.id) ?? 0 }}</span>)</span>
        </span>
      </el-radio-button>
    </el-radio-group>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { GroupSelectionMode } from '@/composables/useGridWorkbench'
import type { GroupChoiceDescriptor } from '@/composables/workbenchDescriptors'

const props = withDefaults(defineProps<{
  choices: GroupChoiceDescriptor[]
  selectedIds: string[]
  counts?: Map<string, number>
  selectionMode?: GroupSelectionMode
  showCounts?: boolean
  guideId?: string
}>(), {
  counts: () => new Map(),
  selectionMode: 'multiple',
  showCounts: true,
  guideId: undefined,
})

defineEmits<{
  'update:selectedIds': [value: string[]]
}>()

// Every group checked means nothing is filtered out.
const allSelected = computed(() =>
  props.choices.length > 1
  && props.choices.every((choice) => props.selectedIds.includes(choice.id)),
)
</script>

<style scoped>
.wb-group-filter {
  flex: 1 1 auto;
  min-width: 0;
}

.wb-group-filter__icon {
  flex: none;
  font-size: 14px;
}

.wb-group-filter__text {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
}

.wb-group-filter__label {
  display: inline-block;
}

.wb-group-filter__count {
  display: inline-block;
  color: inherit;
  font: 400 var(--nk-fs-sm) / 1.2 var(--nk-font);
  letter-spacing: 0;
}

.wb-group-filter__count-num {
  display: inline-block;
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums lining-nums;
  font-weight: 500;
  line-height: 1;
  text-box: trim-both cap alphabetic;
}
</style>
