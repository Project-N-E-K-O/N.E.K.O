<template>
  <span class="level" :title="hint" data-testid="familiar-level" :data-level="level.level">
    <span class="lv">Lv.{{ level.level }}</span>
    <span v-if="bar" class="bar" role="progressbar" :aria-label="hint" :aria-valuenow="percent" aria-valuemin="0" aria-valuemax="100">
      <span class="fill" :style="{ width: `${percent}%` }" />
    </span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { FamiliarLevel } from '@/api/console'

/**
 * How far a familiar has come: its level, counted by the host from how many things it has done.
 * `bar` shows how far it is on the way to the next one.
 */
const props = defineProps<{ level: FamiliarLevel; bar?: boolean }>()
const { t } = useI18n()

/** How many more it takes to reach the next level, said in words. */
const hint = computed(() => t('power.space.growth.toNext', {
  count: Math.max(props.level.next - props.level.done, 0),
  level: props.level.level + 1,
}))
const percent = computed(() => {
  const span = props.level.next - props.level.since
  if (span <= 0) return 0
  return Math.min(100, Math.max(0, Math.round((100 * (props.level.done - props.level.since)) / span)))
})
</script>

<style scoped>
.level { display: inline-flex; align-items: center; gap: 6px; flex: none; }
.lv { padding: 0 6px; font-family: var(--nk-font-num); font-size: var(--nk-fs-xs); font-weight: 500; line-height: 18px; border-radius: var(--nk-r-pill); color: var(--nk-primary-ink); background: var(--nk-primary-soft); white-space: nowrap; }
.bar { display: inline-block; width: 48px; height: 4px; border-radius: var(--nk-r-pill); background: var(--nk-groove); overflow: hidden; }
.fill { display: block; height: 100%; border-radius: var(--nk-r-pill); background: var(--nk-lit); }
</style>
