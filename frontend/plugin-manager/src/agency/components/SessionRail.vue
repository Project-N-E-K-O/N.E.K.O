<template>
  <aside class="rail nk-glass--sky" :class="{ 'rail--strip': strip }" :aria-label="t('shell.sessions')">
    <!-- What is looked for is typed where the name stands: nothing below makes room for it. -->
    <header class="rail__brand" :class="{ 'is-finding': finding && !strip }">
      <!-- The way back to the colony, from any conversation. -->
      <button type="button" class="rail__home" :aria-label="t('shell.home')" :title="t('shell.home')" :aria-current="current || atUsage || elsewhere ? undefined : 'page'" data-testid="to-colony" @click="emit('home')">
        <i class="nk-star nk-star--mark rail__star" aria-hidden="true" />
        <template v-if="!strip"><span class="rail__name">{{ tt('power.name') }}</span><span class="rail__page">{{ t('title') }}</span></template>
      </button>
      <div v-if="!strip" class="rail__field" :inert="!finding || undefined"><input ref="field" v-model="find" type="search" :maxlength="LONGEST" :placeholder="t('shell.findPlaceholder')" :aria-label="t('shell.find')" @keydown.esc.stop="toggleFind"></div>
      <button v-if="!strip" type="button" class="nk-winbtn rail__find" :aria-label="t(finding ? 'rail.find.close' : 'shell.find')" :title="t(finding ? 'rail.find.close' : 'shell.find')" :aria-expanded="finding" data-testid="agency-find" @click="toggleFind"><NekoIcon :icon="finding ? iconX : iconSearch" :size="16" /></button>
    </header>
    <div class="rail__summon">
      <button v-if="!strip" type="button" class="nk-btn nk-btn--secondary nk-btn--block" data-testid="agency-summon" @click="emit('summon')"><NekoIcon :icon="iconPlus" :size="16" /><span>{{ t('shell.summon') }}</span></button>
      <button v-else type="button" class="nk-winbtn rail__plus" :aria-label="t('shell.summon')" :title="t('shell.summon')" data-testid="agency-summon" @click="emit('summon')"><NekoIcon :icon="iconPlus" :size="18" /></button>
    </div>

    <div ref="list" class="rail__list" @keydown="onArrow" @pointerdown.capture="comesDown">
      <p v-if="unread && !rows" class="rail__said" role="status">{{ describe(unread) }}</p>
      <p v-else-if="find.trim() && !strip && !rows && !said.found.value.length && said.state.value === 'done' && !said.failure.value" class="rail__said">{{ t('shell.findNone') }}</p>
      <!-- One list for all groups, so that a familiar that changes groups is seen to go there. -->
      <TransitionGroup name="rail" tag="ul" class="rail__rows">
        <li v-for="item in items" :key="item.key" :class="`rail__item rail__item--${item.type}`">
          <template v-if="item.type === 'head'">
            <span v-if="strip" class="rail__gap" />
            <h2 v-else-if="item.group.kind === 'waiting' || item.group.kind === 'archived'" class="rail__head rail__head--waiting"><span>{{ t(`groups.${item.group.kind}`) }}</span><span class="rail__count">{{ item.group.total }}</span></h2>
            <button v-else type="button" class="rail__head" :aria-expanded="!folded.has(item.group.key)" :data-group="item.group.key" @click="fold(item.group.key)">
              <NekoIcon :icon="iconChevDown" class="rail__chev" :class="{ 'is-folded': folded.has(item.group.key) }" /><span class="rail__title">{{ item.group.kind === 'loose' ? t('groups.loose') : item.group.kind === 'pinned' ? t('rail.pin.group') : item.group.name }}</span>
            </button>
          </template>
          <template v-else-if="item.type === 'row'">
            <SessionLine data-line :row="item.row" :current="item.row.id === current" :strip="strip" :nested="nestedAt.get(item.row.id)" @click="emit('open', item.row.id)" />
            <PinButton v-if="!strip && !shelf && item.row.lasts" class="rail__pin" :row="item.row" @press="press(item.row, $event)" />
          </template>
          <button v-else type="button" class="rail__more" :data-more="item.group.key" :aria-label="strip ? moreWords(item.group) : undefined" :title="strip ? moreWords(item.group) : undefined" @click="toggleAll(item.group.key)">{{ !strip ? moreWords(item.group) : opened.has(item.group.key) ? '−' : `+${item.group.hidden}` }}</button>
        </li>
      </TransitionGroup>
      <p v-if="unpinned" class="rail__said" role="status">{{ describe(unpinned) }}</p>
      <FoundList v-if="lookedFor && (said.found.value.length || said.failure.value || said.state.value !== 'done')" :found="said.found.value" :next="said.next.value" :state="said.state.value" :failure="said.failure.value" @open="(session, place) => emit('open', session, place)" @further="said.further" @more="said.more" />
    </div>

    <!-- What is not at work here: one quiet line, and a page of its own. -->
    <button type="button" class="rail__else" :class="{ 'rail__else--strip': strip }" :aria-current="elsewhere ? 'page' : undefined" :aria-label="strip ? t('outside.title') : undefined" :title="strip ? t('outside.title') : undefined" data-testid="agency-elsewhere" @click="emit('elsewhere')">
      <NekoIcon :icon="iconStack" :size="16" /><template v-if="!strip"><span>{{ t('outside.title') }}</span><NekoIcon :icon="iconChevRight" class="rail__go" /></template>
    </button>
    <footer class="rail__foot">
      <button type="button" class="rail__link" :aria-label="strip ? t('board.usage.entry') : undefined" :title="strip ? t('board.usage.entry') : undefined" :aria-current="atUsage ? 'page' : undefined" data-testid="agency-usage-entry" @click="emit('usage')"><NekoIcon :icon="iconChart" :size="16" /><span v-if="!strip">{{ t('board.usage.entry') }}</span></button>
      <button type="button" class="rail__link" :aria-label="strip ? t('shell.console') : undefined" :title="strip ? t('shell.console') : undefined" data-testid="agency-console" @click="emit('console')"><NekoIcon :icon="iconPanel" :size="16" /><span v-if="!strip">{{ t('shell.console') }}</span></button>
      <button type="button" class="rail__link" :aria-label="strip ? shelfWords : undefined" :title="strip ? shelfWords : undefined" :aria-pressed="shelf" data-testid="agency-archived" @click="toggleShelf"><NekoIcon :icon="shelf ? iconChevLeft : iconBox" :size="16" /><span v-if="!strip">{{ shelfWords }}</span></button>
    </footer>
  </aside>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, reactive, ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconBox, iconChart, iconChevDown, iconChevLeft, iconChevRight, iconPanel, iconPlus, iconSearch, iconStack, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { describeConsoleError } from '@/components/power/powerFormat'
import SessionLine from './SessionLine.vue'
import type { FoundPlace, SessionRow } from '../journal/types'
import { useFound } from '../sessions/found'
import { groupSessions, SHOWN, standsUnder } from '../sessions/groups'
import type { SessionGroup } from '../sessions/groups'
import PinButton from '../sessions/PinButton.vue'
import { useForAWhile } from '../useForAWhile'
import { useAgencyStore } from '../store'
import { useWords } from '../words'

/** The familiars, down the left side: those that wait for the user on top, then project by project. */
const props = withDefaults(defineProps<{ current: string | null; strip: boolean; elsewhere?: boolean; atUsage?: boolean }>(), { elsewhere: false, atUsage: false })
const emit = defineEmits<{ open: [session: string, place?: FoundPlace]; home: []; summon: []; elsewhere: []; console: []; usage: [] }>()
const { t, n } = useWords()
const { t: tt, te } = useI18n()
const store = useAgencyStore()
const describe = (failure: unknown) => describeConsoleError(failure, tt, te)

const find = ref('')
const finding = ref(false)
const field = ref<HTMLInputElement | null>(null)
function toggleFind() {
  finding.value = !finding.value
  if (finding.value) void nextTick(() => setTimeout(() => field.value?.focus({ preventScroll: true }), 30))
  else find.value = ''
}

/** Also in what was said: that is asked of the host, below those whose name or project it is. Longer than this it takes nothing. */
const LONGEST = 200
const FoundList = defineAsyncComponent(() => import('../sessions/FoundList.vue'))
const lookedFor = computed(() => !props.strip && Boolean(find.value.trim()))
const said = useFound(() => (props.strip ? '' : find.value))
/** Why one could not be pinned, until something else is done with the list. */
const { said: unpinned, say: refused } = useForAWhile<unknown>()
/**
 * The pin that a finger or the mouse came down on last, anew each time; null for anything else. A finger comes down on the line while its
 * pin is not to be seen; for the browser that points at the line as well, the pin shows, and the press that follows is on that.
 */
let down: Element | null = null
const comesDown = ({ target }: PointerEvent) => { down = (target as Element).closest('[data-pin]') }
function press({ id, pinned_at }: SessionRow, { currentTarget, detail }: MouseEvent) {
  // (With the keys nothing comes down.)
  if (detail && down !== currentTarget) return emit('open', id)
  void store.pin(id, !pinned_at).catch(refused)
}

const folded = reactive(new Set<string>())
/** Drawn below the one that sent them: both are in one group. */
const nestedAt = computed(() => new Map(groups.value.flatMap((group) => group.rows.flatMap((row, at): [string, 'first' | 'more'][] => {
  const under = standsUnder(row, group.kind)
  return under && group.rows.some((each) => each.id === under) ? [[row.id, group.rows[at - 1]?.id === under ? 'first' : 'more']] : []
}))))
const opened = reactive(new Set<string>())
const fold = (key: string) => { if (!folded.delete(key)) folded.add(key) }
const moreWords = (group: SessionGroup) => (opened.has(group.key) ? t('groups.fewer') : n('groups.more', group.hidden))
const toggleAll = (key: string) => { if (!opened.delete(key)) opened.add(key) }
/** Those that were put away, in the place of the others: read when they are asked for. */
const shelf = ref(false)
const shelfWords = computed(() => t(shelf.value ? 'shell.backToAll' : 'shell.archived'))
function toggleShelf() {
  shelf.value = !shelf.value
  if (shelf.value) void store.loadArchived()
}
const shelved = computed<SessionGroup[]>(() => {
  const words = props.strip ? '' : find.value.trim().toLocaleLowerCase()
  const rows = store.archived.filter((row) => !words || row.name.toLocaleLowerCase().includes(words) || (row.project ?? '').toLocaleLowerCase().includes(words))
  return [{ key: 'archived', kind: 'archived', name: '', rows, hidden: 0, total: rows.length }]
})
const unread = computed(() => (shelf.value ? store.shelfFailure : store.failure))
// A strip of heads has no way out of what was looked for or folded: it goes by neither, and both are as they were once there is room again.
const groups = computed<SessionGroup[]>(() => shelf.value ? shelved.value : groupSessions(store.listed, {
  held: store.held, open: opened, folded: props.strip ? undefined : folded, current: store.journal?.session ?? null, find: props.strip ? '' : find.value,
}))
const rows = computed(() => groups.value.reduce((sum, group) => sum + group.total, 0))
type Item = { type: 'head' | 'more'; key: string; group: SessionGroup } | { type: 'row'; key: string; row: SessionRow }
const items = computed<Item[]>(() => groups.value.flatMap((group): Item[] => [
  { type: 'head', key: `head:${group.key}`, group },
  ...group.rows.map((row): Item => ({ type: 'row', key: row.id, row })),
  ...(group.hidden > 0 || (opened.has(group.key) && group.total > SHOWN) ? [{ type: 'more' as const, key: `more:${group.key}`, group }] : []),
]))

const list = ref<HTMLElement | null>(null)
/** Up and down go from one familiar to the next; Enter, on the line itself, opens it. */
function onArrow(event: KeyboardEvent) {
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  const lines = [...list.value?.querySelectorAll<HTMLElement>('[data-line]') ?? []]
  const at = lines.indexOf(document.activeElement as HTMLElement)
  const next = lines[at < 0 ? 0 : at + (event.key === 'ArrowDown' ? 1 : -1)]
  if (!next) return
  event.preventDefault()
  next.focus()
}
defineExpose({ openFind: () => { if (!finding.value) toggleFind(); else field.value?.focus() } })
</script>

<style scoped>
.rail {
  position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0;
  /* Its sky is the shell's, which lets it run out beyond the edge. The light in it falls on that, so it is no layer of its own. */
  background: none; isolation: auto;
  --nk-ink: var(--nk-ink-sky); --nk-ink-2: var(--nk-ink-sky-2); --nk-ink-3: var(--nk-ink-sky-2); --nk-primary-ink: var(--nk-icon); --nk-tonal-ink: var(--nk-ink-sky);
}
.rail::before { mask: linear-gradient(270deg, transparent, #000 66px); }
.rail__brand { position: relative; display: flex; flex: none; align-items: center; gap: 10px; height: 56px; padding: 0 14px 0 24px; -webkit-app-region: drag; user-select: none; }
.rail__home {
  display: inline-flex; align-items: center; gap: 10px; min-width: 0; height: 34px; margin-left: -8px; padding: 0 8px; border: 0; border-radius: var(--nk-r-row);
  background: none; cursor: pointer; -webkit-app-region: no-drag; transition: background var(--nk-t-fast) var(--nk-ease);
}
.rail__home:hover { background: color-mix(in srgb, var(--nk-card) 60%, transparent); }
.rail__star { width: 15px; height: 15px; }
.rail__name { color: var(--nk-ink); font: var(--nk-fw-title-strong) var(--nk-fs-lg)/1 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .26em); white-space: nowrap; }
.rail__page { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-label); line-height: 1.4; letter-spacing: calc(var(--nk-ls) * .3em); }
.rail__find { flex: none; margin-inline-start: auto; -webkit-app-region: no-drag; color: var(--nk-ink-2); }
.rail__home > span { transition: opacity var(--nk-t-fast) var(--nk-ease); }
.is-finding .rail__home > span { opacity: 0; }
/* It opens from the glass over to the star, and closes back into it. */
.rail__field {
  position: absolute; inset: 11px 54px 11px 52px; display: flex; align-items: center; padding: 0 14px; border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-pill); background: var(--nk-card); color: var(--nk-ink-2);
  visibility: hidden; opacity: 0; clip-path: inset(-6px -6px -6px 100% round 17px); transition: clip-path var(--nk-t-base) var(--nk-ease), opacity var(--nk-t-fast) var(--nk-ease), visibility 0s var(--nk-t-base);
}
.is-finding .rail__field { visibility: visible; opacity: 1; clip-path: inset(-6px round 17px); transition-delay: 0s; -webkit-app-region: no-drag; }
.rail__field input { flex: 1; min-width: 0; border: 0; outline: none; background: none; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.rail__field input::placeholder { overflow: hidden; text-overflow: ellipsis; color: var(--nk-ink-2); opacity: 1; }
.rail__field input::-webkit-search-cancel-button { appearance: none; }
.rail__field:focus-within { border-color: var(--nk-line-strong); }
.rail__summon { flex: none; padding: 4px 20px 6px; }
.rail__list { flex: 1; min-height: 0; padding: 12px 12px 12px; overflow-y: auto; }
.rail__rows { position: relative; margin: 0; padding: 0; list-style: none; }
.rail__item--row { position: relative; padding-top: 2px; }
/* In the place of the time, while the line is pointed at or gone to with the keys: nothing moves for it. Until it is seen, what comes
   down there comes down on the line (see `comesDown`). */
.rail__pin { position: absolute; right: 8px; top: 17px; opacity: 0; pointer-events: none; transition: opacity var(--nk-t-fast) var(--nk-ease); }
.rail__item--row:is(:hover, :focus-within) > .rail__pin { opacity: 1; pointer-events: auto; }
.rail__item--row :deep(.line__end) { transition: opacity var(--nk-t-fast) var(--nk-ease); }
.rail__item--row:has(> .rail__pin):is(:hover, :focus-within) > :deep(.line .line__end) { opacity: 0; }
.rail__item--head:not(:first-child) { padding-top: 14px; }
.rail__head {
  display: flex; align-items: center; gap: 8px; width: 100%; height: 28px; margin: 0; padding: 0 12px; border: 0; border-radius: var(--nk-r-row); background: none;
  text-align: start; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track);
}
button.rail__head { cursor: pointer; }
button.rail__head:hover { color: var(--nk-hover-ink); }
.rail__head--waiting { color: var(--nk-ink); }
.rail__title { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; line-height: 1.5; }
.rail__chev { width: 12px; height: 12px; stroke-width: 2.2; opacity: .8; transition: rotate var(--nk-t-base) var(--nk-ease); }
.rail__chev.is-folded { rotate: -90deg; }
.rail__count { font: var(--nk-type-value); letter-spacing: 0; }
.rail__more { height: 30px; margin-left: 52px; padding: 0 12px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.rail__more:hover { color: var(--nk-hover-ink); }
.rail__said { margin: 14px 12px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.rail__else { display: flex; flex: none; align-items: center; gap: 10px; height: 38px; margin: 0 12px; padding: 0 12px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); text-align: start; }
.rail__else > span { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rail__else:hover, .rail__else[aria-current="page"] { background: color-mix(in srgb, var(--nk-card) 60%, transparent); color: var(--nk-ink); }
.rail__go { width: 12px; height: 12px; opacity: .7; }
.rail__else--strip { justify-content: center; margin-inline: 6px; padding: 0; }
/* Three words side by side in every language: what room they leave is shared out between them. */
.rail__foot { display: flex; flex: none; justify-content: space-between; padding: 8px 14px 14px; }
.rail__link { display: inline-flex; align-items: center; gap: 5px; min-width: 0; height: 34px; padding: 0 6px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: 0; white-space: nowrap; }
.rail__link > span { overflow: hidden; text-overflow: ellipsis; }
.rail__link:hover { background: color-mix(in srgb, var(--nk-card) 60%, transparent); color: var(--nk-hover-ink); }
.rail__link[aria-current="page"] { background: color-mix(in srgb, var(--nk-card) 70%, transparent); color: var(--nk-ink); }
.rail--strip .rail__brand { justify-content: center; padding: 0; }
.rail--strip .rail__summon { display: grid; justify-content: center; padding: 2px 0 6px; }
.rail--strip .rail__plus { width: 40px; height: 40px; background: var(--nk-card); }
.rail--strip .rail__list { padding-inline: 6px; }
.rail--strip .rail__more { display: block; width: 40px; margin-inline: auto; padding: 0; text-align: center; }
.rail--strip .rail__home { margin: 0; padding: 0 12px; }
.rail--strip .rail__foot { flex-direction: column; align-items: center; padding-inline: 0; }
.rail__gap { display: block; width: 24px; height: 1px; margin: 4px auto; background: var(--nk-line); }
.rail__item--head:first-child .rail__gap { visibility: hidden; }

.rail-move { transition: transform var(--nk-t-slow) var(--nk-ease); }
.rail-enter-active { transition: opacity var(--nk-t-base) var(--nk-ease); }
.rail-leave-active { position: absolute; inset-inline: 0; transition: opacity var(--nk-t-fast) var(--nk-ease); }
.rail-enter-from, .rail-leave-to { opacity: 0; }
@media (prefers-reduced-motion: reduce) { .rail-move, .rail-enter-active, .rail-leave-active, .rail__chev, .rail__pin, .rail__field, .rail__home > span, .rail__item--row :deep(.line__end) { transition: none; } }
</style>
