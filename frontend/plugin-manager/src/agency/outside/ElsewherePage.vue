<template>
  <div class="else" data-testid="elsewhere">
    <header class="else__title">
      <h1>{{ t('outside.title') }}</h1>
      <span v-if="store.list" class="nk-num">{{ n('outside.counted', shown.length) }}</span>
    </header>

    <div class="else__bar">
      <!-- Each program is on or off by itself. Those with nothing to show here are not there. -->
      <div class="else__kinds" role="group" :aria-label="t('outside.view.label')">
        <button
          v-for="kind in kinds" :key="kind.runtime" type="button" class="else__kind" :aria-pressed="!off.has(kind.runtime)" :data-kind="kind.runtime"
          :title="[t(off.has(kind.runtime) ? 'outside.kind.off' : 'outside.kind.shown', { kind: kind.name, count: kind.count }), kind.tried ? '' : t('outside.kind.untried')].filter(Boolean).join('\n')"
          @click="toggle(kind.runtime)"
        >
          <KindTag :kind="kind.runtime" class="else__ktag" /><span>{{ kind.name }}</span><span class="nk-num else__n">{{ kind.count }}</span>
        </button>
      </div>
      <div class="else__tools">
        <label class="else__find"><NekoIcon :icon="iconSearch" :size="15" /><input v-model="store.find" type="search" :placeholder="t('outside.find')" :aria-label="t('outside.find')" data-testid="outside-find"></label>
        <PickMenu :word="t(`outside.range.${rangeKey(store.choice.days)}`)" :label="t('outside.range.label')" :picked="String(store.choice.days)" :items="ranges" placement="bottom-start" testid="outside-range" @pick="store.choice.days = Number($event)" />
        <PickMenu :word="t(`outside.view.${store.choice.view}`)" :label="t('outside.view.label')" :picked="store.choice.view" :items="views" placement="bottom-start" testid="outside-view" @pick="store.choice.view = $event as View" />
        <PickMenu v-if="accounts.length > 1" :word="accountWord(store.choice.account)" :label="t('outside.account.label')" :picked="store.choice.account" :items="accountItems" placement="bottom-start" testid="outside-account" @pick="store.choice.account = $event" />
        <button type="button" class="nk-winbtn else__again" :class="{ 'is-asking': asking }" :disabled="asking" :aria-label="t(asking ? 'outside.asking' : 'outside.again')" :title="t(asking ? 'outside.asking' : 'outside.again')" data-testid="outside-again" @click="again"><NekoIcon :icon="iconRefresh" :size="16" /></button>
        <ActionMenu v-if="shareable.length" :items="shareable" :label="t('outside.share.label')" testid="outside-share" @select="dialogs?.share($event)" />
      </div>
    </div>

    <div class="else__stage">
      <div ref="scroller" class="else__list" @scroll.passive="scrolled">
        <p v-if="store.failure" class="else__place" role="status" data-testid="outside-stale">{{ t('outside.stale', { why: describeConsoleError(store.failure, tt, te) }) }}</p>
        <p v-for="place in unanswered" :key="`${place.runtime}:${place.account}`" class="else__place" role="status" :title="place.detail">{{ place.said }}</p>
        <div :style="{ height: `${virtual.getTotalSize()}px` }" class="else__all">
          <div v-for="item in virtual.getVirtualItems()" :key="String(item.key)" class="else__item" :style="{ transform: `translateY(${item.start}px)`, height: `${item.size}px` }">
            <template v-if="items[item.index]?.type === 'head'">
              <h2 class="else__head" :title="head(item.index).folder || undefined"><span class="else__name">{{ head(item.index).name || t('outside.noFolder') }}</span><span class="nk-num else__n">{{ head(item.index).rows.length }}</span></h2>
            </template>
            <button v-else-if="items[item.index]?.type === 'more'" type="button" class="else__more" @click="toggleAll(head(item.index).key)">{{ opened.has(head(item.index).key) ? t('groups.fewer') : n('outside.moreOf', head(item.index).rows.length - head(item.index).shown.length) }}</button>
            <OutsideLine v-else-if="rowAt(item.index)" :row="rowAt(item.index)!" :can="store.can(rowAt(item.index)!.runtime)" :account="accountOf(rowAt(item.index)!)" :now="now" @open="emit('open', rowAt(item.index)!.id)" @act="act($event, rowAt(item.index)!)" />
          </div>
        </div>
      </div>
      <p v-if="store.failure && !store.list" class="else__failed" role="status">{{ describeConsoleError(store.failure, tt, te) }}</p>
      <AgencyGuide v-else-if="store.list" class="else__her" :say="word.say" :action="word.action" small="(max-height: 660px), (max-width: 1100px)" @act="word.act" />
    </div>
    <OutsideDialogs ref="dialogs" />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useVirtualizer } from '@tanstack/vue-virtual'
import { iconRefresh, iconSearch } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ActionMenu from '@/components/console/ActionMenu.vue'
import { describeConsoleError } from '@/components/power/powerFormat'
import AgencyGuide from '../components/AgencyGuide.vue'
import KindTag from '../components/KindTag.vue'
import PickMenu from '../components/PickMenu.vue'
import { kindOf } from '../kinds'
import { useNow } from '../useNow'
import { useWords } from '../words'
import type { Said } from '../words'
import { groupOutside } from './groups'
import type { OutsideGroup } from './groups'
import OutsideDialogs from './OutsideDialogs.vue'
import OutsideLine from './OutsideLine.vue'
import { DAYS, useOutsideStore } from './store'
import type { View } from './store'
import type { OutsideRow } from './types'

/**
 * What the user talked about in other programs, to be gone on with here. By project, like the list
 * of the familiars; it is another page than that one: hundreds of old sessions would drown the few at work.
 */
const emit = defineEmits<{ open: [session: string] }>()
const words = useWords()
const { t, n, said } = words
const { t: tt, te } = useI18n()
const store = useOutsideStore()
const now = useNow()

void store.load()
watch(() => [store.choice.days, store.choice.view, store.choice.account, store.choice.off], () => void store.load())
let typing: ReturnType<typeof setTimeout> | null = null
watch(() => store.find, () => {
  if (typing) clearTimeout(typing)
  typing = setTimeout(() => void store.load(), 200)
})
store.showing = true
onBeforeUnmount(() => {
  store.showing = false
  if (typing) clearTimeout(typing)
})
const asking = computed(() => Boolean(store.list?.asking))
const again = () => void store.refresh()

// -- which of them --------------------------------------------------------------------------------
const off = computed(() => new Set(store.choice.off))
const nameOf = (runtime: string) => kindOf(runtime).short ?? runtime
const kinds = computed(() => (store.list?.abilities ?? []).map((each) => ({ ...each, name: nameOf(each.runtime), count: store.list?.kinds[each.runtime] ?? 0 })).filter((each) => each.count))
function toggle(runtime: string) {
  store.choice.off = off.value.has(runtime) ? store.choice.off.filter((each) => each !== runtime) : [...store.choice.off, runtime]
}
const shown = computed(() => (store.list?.sessions ?? []).filter((row) => !off.value.has(row.runtime)))
const rangeKey = (days: number) => (days ? `d${days}` : 'all')
const ranges = computed(() => DAYS.map((days) => ({ id: String(days), name: t(`outside.range.${rangeKey(days)}`) })))
const views = computed(() => (['usual', 'archived', 'hidden'] as const).map((id) => ({ id, name: t(`outside.view.${id}`) })))
const accounts = computed(() => [...new Set((store.list?.places ?? []).map((place) => place.account))])
// One that is asked for no more (they were given one set of sessions, say) cannot be chosen, nor stay so.
watch(accounts, (now) => { if (store.choice.account && now.length && !now.includes(store.choice.account)) store.choice.account = '' })
const accountWord = (id: string) => (!id ? t('outside.account.any') : id === 'own' ? t('outside.account.own') : store.accountName(id))
const accountItems = computed(() => ['', ...accounts.value].map((id) => ({ id, name: accountWord(id) })))
/** Whose it is, where there is more than one it could be, and it is not the one of this computer. */
const several = computed(() => {
  const by = new Map<string, Set<string>>()
  for (const place of store.list?.places ?? []) by.set(place.runtime, (by.get(place.runtime) ?? new Set()).add(place.account))
  return new Set([...by].filter(([, each]) => each.size > 1).map(([runtime]) => runtime))
})
const accountOf = (row: OutsideRow) => (several.value.has(row.runtime) && row.account !== 'own' ? accountWord(row.account) : '')
/** The programs of which more than one account is known, and that can give all of them one set of sessions. */
const shareable = computed(() => (store.list?.abilities ?? []).filter((each) => each.shares === 'links' && (each.shared || several.value.has(each.runtime)))
  .map((each) => ({ id: each.runtime, label: t('outside.share.item', { kind: nameOf(each.runtime) }), checked: each.shared })))
const unanswered = computed(() => (store.list?.places ?? []).filter((place) => place.state === 'failed').map((place) => ({
  ...place, said: t(several.value.has(place.runtime) ? 'outside.place.failedAs' : 'outside.place.failed', { kind: nameOf(place.runtime), account: accountWord(place.account), why: t(`outside.why.${place.code ?? 'failed'}`) }),
})))

// -- the list, drawn as far as it is looked at -----------------------------------------------------------
const opened = reactive(new Set<string>())
const toggleAll = (key: string) => { if (!opened.delete(key)) opened.add(key) }
type Item = { type: 'head' | 'more'; key: string; group: OutsideGroup } | { type: 'row'; key: string; group: OutsideGroup; row: OutsideRow }
const items = computed<Item[]>(() => groupOutside(shown.value, opened, Boolean(store.find.trim())).flatMap((group): Item[] => [
  { type: 'head', key: `head:${group.key}`, group },
  ...group.shown.map((row): Item => ({ type: 'row', key: row.id, group, row })),
  ...(group.shown.length < group.rows.length || opened.has(group.key) ? [{ type: 'more' as const, key: `more:${group.key}`, group }] : []),
]))
const head = (index: number) => items.value[index]!.group
function rowAt(index: number): OutsideRow | null {
  const item = items.value[index]
  return item?.type === 'row' ? item.row : null
}
const HEIGHT = { head: 46, row: 46, more: 38 }
const scroller = ref<HTMLElement | null>(null)
const virtual = useVirtualizer(computed(() => ({
  count: items.value.length, getScrollElement: () => scroller.value, overscan: 12,
  estimateSize: (index: number) => HEIGHT[items.value[index]?.type ?? 'row'], getItemKey: (index: number) => items.value[index]?.key ?? index,
})))
watch(items, () => virtual.value.measure())
/** Where the list was, for whoever comes back from one of them. */
const scrolled = () => { store.at = scroller.value?.scrollTop ?? 0 }
watch([scroller, () => items.value.length], async ([element, count], [had, before]) => {
  // The page is made anew for whoever comes back, and the list may be there before it.
  if (!element || !count || !store.at || (before && element === had)) return
  const at = store.at
  await nextTick()
  element.scrollTop = at
}, { flush: 'post' })

// -- what she says, and what can be done ------------------------------------------------------------------
const word = computed<{ say: string | Said[]; action: string; act: () => void }>(() => {
  const nothing = () => {}
  const latest = shown.value.reduce<OutsideRow | null>((most, row) => (!row.missing && (row.updated_at ?? 0) > (most?.updated_at ?? 0) ? row : most), null)
  if (store.choice.view === 'hidden') return { say: t('outside.her.hidden'), action: '', act: nothing }
  if (latest) {
    const title = latest.title || t('outside.untitled')
    return { say: said('outside.her.found', { kind: nameOf(latest.runtime), title: title.length > 24 ? `${title.slice(0, 23)}…` : title }, shown.value.length), action: t('outside.her.open'), act: () => emit('open', latest.id) }
  }
  // Some do not say when one was last used, and some are there no more: there are these all the same.
  if (shown.value.length) return { say: said('outside.her.some', {}, shown.value.length), action: '', act: nothing }
  if (asking.value) return { say: t('outside.her.asking'), action: '', act: nothing }
  if (!store.list?.places.length) return { say: t('outside.her.nobody'), action: '', act: nothing }
  return store.choice.days && !store.find.trim()
    ? { say: t('outside.her.none'), action: t('outside.her.wider'), act: () => { store.choice.days = 0 } }
    : { say: t('outside.her.none'), action: '', act: nothing }
})
const dialogs = ref<InstanceType<typeof OutsideDialogs> | null>(null)
const act = (what: string, row: OutsideRow) => dialogs.value?.act(what, row)
</script>

<style scoped>
.else { display: grid; grid-template-rows: auto auto minmax(0, 1fr); grid-template-columns: minmax(0, 1fr); width: 100%; max-width: 1200px; margin-inline: auto; padding: 0 40px 0; overflow: hidden; }
.else__title { display: flex; align-items: baseline; gap: 16px; min-height: 62px; }
.else__title h1 { margin: 0; color: var(--nk-ink); font: var(--nk-fw-thin) 42px/1.4 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .2em); }
.else__title span { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .12em); }
.else__bar { display: grid; row-gap: 10px; padding: 8px 0 14px; }
.else__kinds { display: flex; flex-wrap: wrap; gap: 8px; }
.else__kind { display: inline-flex; align-items: center; gap: 8px; height: 34px; padding: 0 14px 0 8px; border: 0; border-radius: var(--nk-r-pill); background: color-mix(in srgb, var(--nk-card) 82%, transparent); box-shadow: 0 0 0 .75px var(--nk-card-edge); cursor: pointer; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); transition: background var(--nk-t-base) var(--nk-ease), opacity var(--nk-t-base) var(--nk-ease); }
.else__kind:hover { background: var(--nk-card); }
.else__kind[aria-pressed="false"] { background: none; color: var(--nk-ink-3); box-shadow: inset 0 0 0 .75px var(--nk-line); }
.else__kind[aria-pressed="false"] .else__ktag { filter: grayscale(1); opacity: .5; }
.else__ktag { position: static; }
.else__n { color: var(--nk-ink-3); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; }
.else__tools { display: flex; align-items: center; gap: 4px; min-width: 0; }
.else__find { display: flex; flex: 0 1 280px; align-items: center; gap: 8px; min-width: 0; height: 34px; margin-inline-end: 8px; padding: 0 14px; border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-pill); background: color-mix(in srgb, var(--nk-card) 70%, transparent); color: var(--nk-ink-2); }
.else__find input { flex: 1; min-width: 0; border: 0; outline: none; background: none; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.else__find input::placeholder { color: var(--nk-ink-2); opacity: 1; }
.else__find input::-webkit-search-cancel-button { appearance: none; }
.else__find:focus-within { border-color: var(--nk-line-strong); }
.else__again { color: var(--nk-ink-2); }
.is-asking :deep(svg) { animation: else-turn 1.6s linear infinite; }
@keyframes else-turn { to { rotate: 360deg; } }
.else__stage { display: grid; grid-template-columns: minmax(0, 1fr) 300px; column-gap: 24px; min-height: 0; }
.else__list { min-height: 0; margin-inline: -12px 0; padding-bottom: 20px; overflow-y: auto; }
.else__all { position: relative; }
.else__item { position: absolute; inset: 0 0 auto; display: grid; align-items: center; }
.else__head { display: flex; align-self: end; align-items: baseline; gap: 10px; min-width: 0; margin: 0; padding: 0 12px 6px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.else__name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.else__more { justify-self: start; height: 30px; margin-inline-start: 40px; padding: 0 12px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.else__more:hover { color: var(--nk-hover-ink); }
.else__place { margin: 0; padding: 4px 12px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.else__her { grid-column: 2; align-self: end; justify-self: end; padding-bottom: 20px; --nk-guide-pet: 208px; --nk-guide-w: 300px; --nk-guide-font: var(--nk-fs-md); }
.else__failed { grid-column: 1 / -1; margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
@media (max-width: 1100px) { .else { padding-inline: 24px; } .else__stage { grid-template-columns: minmax(0, 1fr); } .else__her { grid-column: 1; justify-self: stretch; } }
@media (prefers-reduced-motion: reduce) { .is-asking :deep(svg) { animation: none; } .else__kind { transition: none; } }
</style>
