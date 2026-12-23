<template>
  <table class="reqs" data-testid="request-table">
    <thead><tr><th v-for="column in (['time', 'who', 'read', 'written', 'rate'] as const)" :key="column" :class="`reqs__${column}`" scope="col">{{ t(`board.usage.columns.${column}`) }}</th><th class="reqs__open" /></tr></thead>
    <tbody v-for="item in requests" :key="item.id" :class="{ 'is-open': open === item.id }" :data-request="item.id">
      <tr class="reqs__row" @click="open = open === item.id ? null : item.id">
        <td class="reqs__time">{{ momentWords(item.at, now, locale) }}</td>
        <td class="reqs__who">
          <span class="reqs__name"><b>{{ item.session?.name ?? t('board.unknown') }}</b><span v-if="item.commission" @pointerenter="titleWhenCut">{{ item.commission.title }}</span></span>
          <span v-if="marksOf(item).length" class="reqs__marks"><span v-for="mark in marksOf(item)" :key="mark.words" :class="{ 'is-heed': mark.heed }">{{ mark.words }}</span></span>
        </td>
        <td class="reqs__read">{{ say(item.read) }}</td>
        <td class="reqs__written">{{ say(item.written) }}</td>
        <td class="reqs__rate">{{ item.rate === null ? t('board.unknown') : `${rateWords(item.rate, locale)} ${t('board.perSecond')}` }}</td>
        <td class="reqs__open"><button type="button" :aria-expanded="open === item.id" :aria-label="t('board.usage.each')" @click.stop="open = open === item.id ? null : item.id"><NekoIcon :icon="iconChevDown" class="reqs__chev" /></button></td>
      </tr>
      <tr v-if="open === item.id" class="reqs__more"><td /><td colspan="5">
        <dl><div v-for="line in detailOf(item)" :key="line.name"><dt>{{ line.name }}</dt><dd>{{ line.value }}</dd></div></dl>
      </td></tr>
    </tbody>
  </table>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { titleWhenCut } from '@/utils/cutTitle'
import { amountWords, rateWords, shareOf, shareWords } from './numbers'
import type { UsageRequest } from './types'
import { momentWords, spanWords } from '../format'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** Every request, the latest first. What is not among the five columns is in the line that opens under it. */
defineProps<{ requests: readonly UsageRequest[] }>()
const words = useWords()
const { t } = words
const { locale } = useI18n()
const now = useNow()
const open = ref<number | null>(null)
const say = (amount: number) => amountWords(amount, locale.value)
const marksOf = (item: UsageRequest) => [
  ...(item.missed ? [{ words: t('board.usage.missed'), heed: true }] : []),
  ...(item.compacted ? [{ words: t('board.usage.compacted'), heed: false }] : []),
  ...(item.fallback ? [{ words: t('board.usage.fallback'), heed: true }] : []),
  ...(item.part !== 'work' ? [{ words: t(`board.usage.part.${item.part}`), heed: false }] : []),
]
const detailOf = (item: UsageRequest) => [
  { name: t('board.usage.readParts.cached'), value: `${say(item.cached)} · ${shareWords(shareOf(item.cached, item.read), locale.value)}` },
  { name: t('board.usage.readParts.fresh'), value: say(item.fresh) },
  ...(item.thought ? [{ name: t('board.usage.detail.thought'), value: say(item.thought) }] : []),
  ...(item.first_output_ms !== null ? [{ name: t('board.usage.detail.first'), value: spanWords(item.first_output_ms / 1000, words) }] : []),
  ...(item.seconds !== null ? [{ name: t('board.usage.detail.took'), value: spanWords(item.seconds, words) }] : []),
  ...(item.context !== null && item.window ? [{ name: t('board.usage.detail.context'), value: shareWords(shareOf(item.context, item.window), locale.value) }] : []),
  { name: t('board.usage.detail.part'), value: t(`board.usage.part.${item.part}`) },
  ...(item.model ? [{ name: t('board.usage.detail.model'), value: item.model }] : []),
]
</script>

<style scoped>
.reqs { width: 100%; border-collapse: collapse; table-layout: fixed; }
.reqs th { padding: 0 0 8px; border-bottom: 1px solid var(--nk-line); text-align: start; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.reqs :is(.reqs__read, .reqs__written, .reqs__rate) { text-align: end; }
.reqs__time { width: 104px; }
.reqs__read, .reqs__written { width: 92px; }
.reqs__rate { width: 88px; }
.reqs__open { width: 40px; text-align: end; }
.reqs__row { cursor: pointer; }
.reqs__row td { padding: 9px 0; border-bottom: 1px solid color-mix(in srgb, var(--nk-line) 55%, transparent); vertical-align: top; color: var(--nk-ink); font: var(--nk-type-value); font-variant-numeric: tabular-nums; letter-spacing: 0; line-height: 24px; }
.is-open .reqs__row td { border-bottom-color: transparent; }
.reqs__row:hover td { background: color-mix(in srgb, var(--nk-primary) 7%, transparent); }
.reqs td.reqs__time { color: var(--nk-ink-2); }
.reqs td.reqs__who { padding-inline-end: 20px; }
.reqs__name { display: flex; align-items: baseline; gap: 10px; min-width: 0; font: var(--nk-type-hint); line-height: 24px; letter-spacing: var(--nk-type-hint-track); }
.reqs__name b { flex: none; font-weight: 500; }
.reqs__name span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); }
.reqs__marks { display: flex; flex-wrap: wrap; gap: 2px 14px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.reqs__marks .is-heed { color: var(--nk-warn); }
.reqs__open button { display: inline-grid; place-items: center; width: 24px; height: 24px; padding: 0; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-3); }
.reqs__open button:hover { background: var(--nk-primary-soft); color: var(--nk-hover-ink); }
.reqs__chev { width: 13px; height: 13px; transition: rotate var(--nk-t-base) var(--nk-ease); }
.is-open .reqs__chev { rotate: 180deg; }
.reqs__more td { padding: 6px 0 16px; border-bottom: 1px solid color-mix(in srgb, var(--nk-line) 55%, transparent); }
/* Three times a name with its number right beside it, together as wide as the table. */
.reqs__more dl { display: grid; grid-template-columns: repeat(3, max-content minmax(0, 1fr)); align-items: baseline; gap: 6px 12px; margin: 0; }
.reqs__more dl > div { display: contents; }
.reqs__more dt { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.reqs__more dd { min-width: 0; margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; }
@media (prefers-reduced-motion: reduce) { .reqs__chev { transition: none; } }
</style>
