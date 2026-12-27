<template>
  <div class="under">
    <el-popover v-model:visible="opened" trigger="click" placement="top-start" :width="280" popper-class="agency-pop" :persistent="false">
      <template #reference><button type="button" class="plain" data-testid="under-kind"><KindTag :kind="row.runtime" class="plain__mark" /><span class="is-code">{{ kindName }}</span><NekoIcon :icon="iconChevDown" class="plain__caret" /></button></template>
      <div class="card" data-testid="kind-card">
        <strong class="card__name">{{ kind.full ?? t('kind.house') }}</strong>
        <p v-if="row.model" class="card__model">{{ row.model }}</p>
        <ul v-if="can.length"><li v-for="line in can" :key="line.words" :class="{ 'is-heed': line.heed }"><NekoIcon :icon="line.icon" :size="15" /><span>{{ line.words }}</span></li></ul>
      </div>
    </el-popover>
    <span v-if="permission" class="plain plain--said" :title="permission.about" data-testid="under-permission"><NekoIcon :icon="iconShield" :size="15" /><span>{{ permission.words }}</span></span>
    <span v-if="row.workdir" class="plain plain--said plain--path" :title="row.workdir" data-testid="under-directory"><NekoIcon :icon="iconFolder" :size="15" /><span class="is-code plain__path">{{ row.workdir }}</span></span>
    <slot />
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useEventListener } from '@vueuse/core'
import { iconChart, iconChat, iconChevDown, iconFolder, iconShield } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import KindTag from './KindTag.vue'
import type { KindAbilities, SessionRow } from '../journal/types'
import { kindOf } from '../kinds'
import { asksOf } from '../summon/kindRow'
import { useWords } from '../words'

/** Under the input, in small words: which kind of familiar it is, what it asks before doing, where it works. At its end, how it stands (`board/SmallNumbers.vue`). */
const props = defineProps<{ row: SessionRow; abilities: KindAbilities | null }>()
const { t } = useWords()
const opened = ref(false)
/** Escape puts the card away, and does nothing else then: not what it means to a question that stands above it. */
useEventListener(window, 'keydown', (event) => {
  if (event.key !== 'Escape' || !opened.value) return
  event.stopPropagation()
  if (document.activeElement?.closest('.agency-pop')) document.querySelector<HTMLElement>('[data-testid="under-kind"]')?.focus()
  opened.value = false
}, { capture: true })
const kind = computed(() => kindOf(props.row.runtime))
const kindName = computed(() => kind.value.short ?? t('kind.house'))
/** Nothing is said of a kind of which it is not known. */
const asks = computed(() => (props.abilities ? asksOf(props.abilities) : 'untried'))
const permission = computed(() => (props.abilities ? { words: t(`kind.asks.${asks.value}.short`), about: t(`kind.asks.${asks.value}.long`) } : null))
/** What it can do, in plain words; what the user should know before trusting it stands out. */
const can = computed(() => {
  const able = props.abilities
  if (!able) return []
  return [
    { icon: iconShield, words: t(`kind.asks.${asks.value}.long`), heed: asks.value !== 'every_tool' },
    { icon: iconChat, words: t(able.steer_mid_turn ? 'kind.hears.now' : 'kind.hears.later'), heed: false },
    { icon: iconChart, words: t(`kind.usage.${able.usage}`), heed: able.usage === 'none' },
  ]
})
</script>

<style scoped>
.under { container-type: inline-size; display: flex; align-items: center; gap: 4px; min-width: 0; height: 34px; margin-top: 6px; padding: 0 4px; }
.plain { display: inline-flex; flex: none; align-items: center; gap: 6px; height: 28px; padding: 0 8px; border: 0; border-radius: var(--nk-r-row); background: none; color: var(--nk-ink-2); font: var(--nk-type-hint); font-size: var(--nk-fs-xs); letter-spacing: calc(var(--nk-ls) * .06em); }
button.plain { cursor: pointer; transition: background var(--nk-t-fast) var(--nk-ease); }
button.plain:hover { background: var(--nk-primary-soft); }
.plain__mark { --nk-ktag-size: 17px; --nk-ktag-mark: 13px; flex: none; }
.plain__caret { width: 11px; height: 11px; stroke-width: 2.2; }
.plain--path { flex: 0 1 auto; min-width: 0; }
.plain__path { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.plain--said { flex: 0 1 auto; min-width: 0; }
/* Where there is not room for both, the path gives way: what it asks before doing is read whole. */
@container (min-width: 561px) { .plain--said:not(.plain--path) { flex-shrink: 0; } }
.plain--said > .nk-icon { flex: none; }
.plain--said > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* No room for a path that would only be its first letters. */
@container (max-width: 560px) { .plain--path { display: none; } }
.is-code { font-family: var(--nk-font-mono); font-size: 11.5px; letter-spacing: 0; }
.card__name { display: block; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-page-title-track); }
.card__model { margin: 2px 0 0; color: var(--nk-ink-2); font: 400 12px/1.5 var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; }
.card ul { display: grid; row-gap: 8px; margin: 12px 0 0; padding: 0; list-style: none; }
.card li { display: grid; grid-template-columns: 15px minmax(0, 1fr); column-gap: 10px; align-items: start; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.card li .nk-icon { margin-top: 3px; }
.card li.is-heed { color: var(--nk-warn); }
</style>

<style>
.agency-pop.el-popover.el-popper { padding: 16px 18px; border: var(--nk-stroke) solid var(--nk-line-strong); border-radius: var(--nk-r-card); background: var(--nk-surface-solid); box-shadow: var(--nk-shadow-2); text-align: start; word-break: normal; }
</style>
