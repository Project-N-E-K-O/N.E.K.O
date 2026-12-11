<template>
  <!-- The plugin's own switch, with how it stands: a small card out of the state on its page's bar. -->
  <PopCard from="above-start" :aria-labelledby="titleId" data-testid="plugin-use-card" @close="emit('close', $event)">
    <h2 :id="titleId" class="use-card__name">{{ name }}</h2>
    <p class="use-card__state">
      <StateDot :kind="state.kind" :text="state.text" data-testid="plugin-use-state" />
      <router-link v-if="diagnoseTo" class="use-card__link" :to="diagnoseTo" data-testid="detail-diagnose">{{ w('installed.diagnose') }}</router-link>
    </p>
    <div class="use-card__row">
      <span :id="rowId">{{ d('use.row') }}</span>
      <!-- Not disabled while it is at it: the keyboard would lose its place on it. -->
      <el-switch :model-value="used" :aria-labelledby="rowId" :class="{ 'is-busy': busy }" :aria-busy="busy" data-testid="plugin-detail-switch" @update:model-value="flip($event === true)" />
    </div>
    <p class="use-card__then">{{ d(`use.${then}`) }}</p>
  </PopCard>
</template>

<script setup lang="ts">
import { computed, useId } from 'vue'
import type { RouteLocationRaw } from 'vue-router'
import PopCard from '@/components/console/PopCard.vue'
import StateDot, { type StateKind } from '@/components/console/StateDot.vue'
import { usePluginConsoleWords } from '@/components/plugin/console/words'
import { usePluginDetailWords } from './words'

const props = defineProps<{
  name: string
  state: { kind: StateKind; text: string }
  /** Where to look into it, for a plugin stopped by an error. */
  diagnoseTo?: RouteLocationRaw | null
  /** It runs, whatever is under way. */
  running: boolean
  used: boolean
  /** Its switch is under way, or the host is bringing it up: there is nothing to switch yet. */
  busy: boolean
  /** It only starts and stops: a workbench project never starts with N.E.K.O. */
  once?: boolean
}>()
const emit = defineEmits<{ flip: [on: boolean]; close: [back: boolean] }>()
const { w } = usePluginConsoleWords()
const { d } = usePluginDetailWords()
const titleId = useId()
const rowId = useId()

/** What pressing it does. One in use that does not run (it fell over, or was stopped from its menu) has nothing to stop. */
const then = computed(() => (props.once ? (props.used ? 'thenOffOnce' : 'thenOnOnce') : !props.used ? 'thenOn' : props.running ? 'thenOff' : 'thenOffIdle'))

function flip(on: boolean) {
  if (!props.busy) emit('flip', on)
}
</script>

<style scoped>
.use-card__name { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-row-track); overflow-wrap: anywhere; }
.use-card__state { display: flex; align-items: center; flex-wrap: wrap; gap: 4px var(--nk-s-3); margin: 8px 0 0; }
.use-card__link { color: var(--nk-primary-ink); font: var(--nk-type-note); font-weight: 500; text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px; }
.use-card__link:hover { text-decoration-color: currentColor; }
.use-card__link:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; border-radius: 4px; }
.use-card__row { display: flex; align-items: center; justify-content: space-between; gap: var(--nk-s-4); margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--nk-line); color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.use-card__row .is-busy { opacity: .55; cursor: progress; }
.use-card__then { margin: 8px 0 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); text-wrap: pretty; }
</style>
