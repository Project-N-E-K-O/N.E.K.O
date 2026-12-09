<template>
  <div class="wb-layout-switcher" :data-yui-guide-id="guideId">
    <el-radio-group
      :model-value="layoutMode"
      size="small"
      class="wb-layout-group"
      :aria-label="$t('plugins.layoutLabel')"
      @update:model-value="(v: LayoutMode) => $emit('update:layoutMode', v)"
    >
      <el-radio-button
        v-for="choice in choices"
        :key="choice.value"
        :value="choice.value"
        :title="choice.label"
        :aria-label="choice.label"
        :data-layout-mode="choice.value"
      >
        <svg
          v-if="choice.value === 'list'"
          class="wb-layout-switcher__icon"
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
        >
          <path
            d="M2.5 4h1.5M6.5 4h7M2.5 8h1.5M6.5 8h7M2.5 12h1.5M6.5 12h7"
            stroke="currentColor"
            stroke-width="1.5"
            stroke-linecap="round"
          />
        </svg>
        <svg
          v-else-if="choice.value === 'single'"
          class="wb-layout-switcher__icon"
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
        >
          <rect x="2.25" y="2.5" width="11.5" height="4.5" rx="1.25" stroke="currentColor" stroke-width="1.5" />
          <rect x="2.25" y="9" width="11.5" height="4.5" rx="1.25" stroke="currentColor" stroke-width="1.5" />
        </svg>
        <svg
          v-else-if="choice.value === 'double'"
          class="wb-layout-switcher__icon"
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
        >
          <rect x="2" y="2.5" width="5" height="11" rx="1.25" stroke="currentColor" stroke-width="1.5" />
          <rect x="9" y="2.5" width="5" height="11" rx="1.25" stroke="currentColor" stroke-width="1.5" />
        </svg>
        <svg
          v-else
          class="wb-layout-switcher__icon"
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
        >
          <rect x="2" y="2" width="4.8" height="4.8" rx="1" stroke="currentColor" stroke-width="1.5" />
          <rect x="9.2" y="2" width="4.8" height="4.8" rx="1" stroke="currentColor" stroke-width="1.5" />
          <rect x="2" y="9.2" width="4.8" height="4.8" rx="1" stroke="currentColor" stroke-width="1.5" />
          <rect x="9.2" y="9.2" width="4.8" height="4.8" rx="1" stroke="currentColor" stroke-width="1.5" />
        </svg>
        <span class="wb-layout-switcher__sr">{{ choice.label }}</span>
      </el-radio-button>
    </el-radio-group>
  </div>
</template>

<script setup lang="ts">
import type { LayoutMode } from '@/composables/useGridWorkbench'
import type { LayoutChoiceDescriptor } from '@/composables/workbenchDescriptors'

defineProps<{
  layoutMode: LayoutMode
  choices: LayoutChoiceDescriptor[]
  guideId?: string
}>()

defineEmits<{
  'update:layoutMode': [value: LayoutMode]
}>()
</script>

<style scoped>
.wb-layout-switcher {
  display: flex;
  align-items: center;
  flex: 0 1 auto;
  min-width: 0;
  max-width: 100%;
  padding-bottom: 4px;
}

.wb-layout-switcher :deep(.wb-layout-group) {
  max-width: 100%;
}

.wb-layout-switcher__icon {
  width: 16px;
  height: 16px;
  display: block;
  flex: none;
}

.wb-layout-switcher__sr {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
  border: 0;
}
</style>
