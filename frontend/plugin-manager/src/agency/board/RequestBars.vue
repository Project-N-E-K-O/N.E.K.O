<template>
  <!-- The last requests, the oldest on the left: what each read, used again and new. Where the pointer is, one line says it. -->
  <figure class="rbars" data-testid="request-bars">
    <figcaption>{{ t('board.usage.chart', { count: requests.length }) }}<span class="rbars__key"><i class="nk-swatch nk-split__part--1" />{{ t('board.usage.readParts.cached') }}<i class="nk-swatch nk-split__part--main" />{{ t('board.usage.readParts.fresh') }}</span></figcaption>
    <div class="rbars__plot" @pointermove="point" @pointerleave="hot = null">
      <span class="rbars__line" :style="{ bottom: `${(tick / most) * 100}%` }"><b>{{ amountWords(tick, locale) }}</b></span>
      <span v-for="(item, index) in drawn" :key="item.id" class="rbars__one" :class="{ 'is-dim': hot !== null && hot !== index }">
        <i class="nk-split__part--main" :style="{ height: `${(item.fresh / most) * 100}%` }" /><i class="nk-split__part--1" :style="{ height: `${(item.cached / most) * 100}%` }" />
      </span>
    </div>
    <p class="rbars__said" role="status">{{ said }}</p>
  </figure>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { amountWords } from './numbers'
import type { UsageRequest } from './types'
import { momentWords } from '../format'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** `requests`: the latest first, as they are listed under it. */
const props = defineProps<{ requests: readonly UsageRequest[] }>()
const { t } = useWords()
const { locale } = useI18n()
const now = useNow()
const drawn = computed(() => [...props.requests].reverse())
const top = computed(() => Math.max(1, ...props.requests.map((item) => item.read)))
/** One line across, at a round amount in the upper half: enough to tell how large the bars are. */
const tick = computed(() => {
  const power = 10 ** Math.floor(Math.log10(top.value))
  return [5, 2, 1].map((each) => each * power).find((each) => each <= top.value * 0.95) ?? power
})
const most = computed(() => top.value * 1.04)
const hot = ref<number | null>(null)
const said = computed(() => {
  const item = hot.value === null ? null : drawn.value[hot.value]
  if (!item) return ''
  const say = (amount: number) => amountWords(amount, locale.value)
  return [momentWords(item.at, now.value, locale.value), item.commission?.title, `${t('board.usage.readParts.cached')} ${say(item.cached)}`, `${t('board.usage.readParts.fresh')} ${say(item.fresh)}`, `${t('board.usage.readParts.written')} ${say(item.written)}`].filter(Boolean).join(' · ')
})
function point(event: PointerEvent) {
  const box = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const at = Math.floor(((event.clientX - box.left) / box.width) * drawn.value.length)
  hot.value = at >= 0 && at < drawn.value.length ? at : null
}
</script>

<style scoped>
.rbars { margin: 0; }
.rbars figcaption { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 12px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.rbars__key { display: inline-flex; align-items: center; gap: 6px; }
.rbars__key .nk-swatch:not(:first-child) { margin-inline-start: 12px; }
.rbars__plot { position: relative; isolation: isolate; display: grid; margin-inline-start: 58px; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); align-items: end; height: 132px; box-shadow: 0 1px 0 var(--nk-line); }
.rbars__line { position: absolute; z-index: -1; inset-inline: 0; height: 0; border-top: 1px solid var(--nk-line); pointer-events: none; }
.rbars__line b { position: absolute; inset-inline-end: calc(100% + 10px); top: 0; translate: 0 -50%; white-space: nowrap; color: var(--nk-ink-3); font: var(--nk-type-value); font-size: var(--nk-fs-xs); font-weight: 400; letter-spacing: 0; }
/* Each takes its whole share of the width, so that the pointer always stands on one; the bar in it is narrower. */
.rbars__one { display: flex; flex-direction: column; justify-content: flex-end; row-gap: 2px; height: 100%; padding-inline: 12%; transition: opacity var(--nk-t-fast) var(--nk-ease); }
.rbars__one.is-dim { opacity: .45; }
.rbars__one i { flex: none; max-width: 22px; width: 100%; margin-inline: auto; background: var(--nk-split-c); }
.rbars__one i:first-child { border-radius: 3px 3px 0 0; }
.rbars__said { min-height: 20px; margin: 8px 0 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-type-note); font-variant-numeric: tabular-nums; letter-spacing: var(--nk-type-note-track); }
@media (prefers-reduced-motion: reduce) { .rbars__one { transition: none; } }
</style>
