<template>
  <!-- What NekoPower takes of the machine. Its switch is in the window's titlebar. -->
  <div v-if="metrics" class="power-bar" data-testid="power-meters">
    <span class="meter">
      {{ t('power.home.cpu') }}
      <span class="bar" role="presentation"><i :style="{ width: `${cpu}%` }" /></span>
      {{ cpu.toFixed(0) }}%
    </span>
    <span class="meter">
      {{ t('power.home.memory') }}
      <span class="bar" role="presentation"><i :style="{ width: `${memory}%` }" /></span>
      {{ formatBytes(metrics.total_memory_mb * 1024 * 1024) }}
    </span>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getAllMetrics } from '@/api/metrics'
import type { GlobalMetrics } from '@/types/api'
import { formatBytes } from '../powerFormat'

const { t } = useI18n()
const metrics = ref<GlobalMetrics | null>(null)
// How often the two meters are read, in milliseconds. They are an aside: a read that fails is skipped.
const METERS_MS = 5000
let timer: ReturnType<typeof setInterval> | null = null

const cpu = computed(() => Math.min(100, Math.max(0, metrics.value?.total_cpu_percent ?? 0)))
const memory = computed(() => Math.min(100, Math.max(0, metrics.value?.total_memory_percent ?? 0)))

async function readMeters() {
  try {
    metrics.value = (await getAllMetrics()).global ?? null
  } catch {
    /* Left as they were. */
  }
}

onMounted(() => {
  void readMeters()
  timer = setInterval(() => { void readMeters() }, METERS_MS)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
.power-bar, .meter { display: flex; align-items: center; }
.power-bar { justify-content: flex-end; gap: var(--nk-s-5); flex-wrap: wrap; color: var(--nk-ink-2); font: 400 var(--nk-fs-xs) / 1 var(--nk-font-num); font-variant-numeric: tabular-nums; }
.meter { gap: 8px; white-space: nowrap; }
.bar, .bar i { border-radius: var(--nk-r-pill); }
.bar { display: inline-block; width: 72px; height: 6px; background: var(--nk-groove); overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--nk-lit); transition: width var(--nk-t-base) var(--nk-ease); }
@media (prefers-reduced-motion: reduce) { .bar i { transition: none; } }
</style>
