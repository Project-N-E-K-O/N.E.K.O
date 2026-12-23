<template>
  <div class="nk-card limits">
    <SettingRow name="一件活最多连着办多久" hint="到了就停下来，问你要不要接着办"><span class="limits__n"><el-input-number v-model="hours" :min="1" :max="24" controls-position="right" /><small>小时</small></span></SettingRow>
    <SettingRow name="一件活最多来回多少条" hint="它们不报用了多少，只能这样替你数着"><span class="limits__n"><el-input-number v-model="messages" :min="10" :max="500" :step="10" controls-position="right" /><small>条</small></span></SettingRow>
  </div>
</template>
<script setup lang="ts">
import { ref } from 'vue'
import SettingRow from '@/components/console/SettingRow.vue'
const hours = ref(4)
const messages = ref(60)
</script>
<style scoped>
.limits { padding: 4px var(--nk-s-6); }
.limits__n { display: inline-flex; align-items: center; gap: 10px; }
.limits__n small { min-width: 28px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.limits :deep(.el-input-number) { width: 112px; }
</style>
