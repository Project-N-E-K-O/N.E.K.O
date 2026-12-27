<template>
  <div class="stream">
    <div ref="scroller" class="stream__scroll" :class="{ 'is-behind': behind }" tabindex="-1" data-testid="talk" @scroll.passive="onScroll" @wheel.passive="leave" @keydown="leave" @pointerdown.self="letGo" @touchmove.passive="letGo">
      <!-- What the user said themselves, and that nothing can be read, wait for nothing. -->
      <div ref="inner" class="stream__inner" :class="{ 'is-drawn': drawn || unreadable || waiting.length }">
        <div class="stream__col" :style="{ height: `${total}px` }">
          <div class="stream__turns" :style="{ transform: `translateY(${offset}px)` }">
            <div v-for="item in items" :key="String(item.key)" :ref="measure" :data-index="item.index">
              <TurnBlock
                :hold="turns[item.index]!" :row="row" :latest="turns[item.index] === latest" :fresh="isFresh(turns[item.index]!.id)" :queued="isWaiting(turns[item.index]!)" :taking="taking" :since="since"
                @again="again(turns[item.index]!.id)" @back="emit('waiting', $event)" @again-said="emit('again-said', $event)"
              />
            </div>
          </div>
        </div>
        <p v-if="unreadable" class="stream__empty stream__empty--bad" role="status">
          {{ describe(journal.failed.value) }}
          <button type="button" class="textlink" @click="journal.load()">{{ t('turn.readAgain') }}</button>
        </p>
        <!-- What was said and is not among the entries yet. -->
        <div v-if="waiting.length" class="stream__sent">
          <BriefBubble v-for="item in waiting" :key="item.id" :from="t('turn.you')" time="" :text="item.text" :state="item.state === 'failed' ? 'failed' : null" fresh>
            <span v-if="item.state === 'failed'" class="stream__lost">
              {{ describe(item.failure) }}
              <button type="button" class="textlink" @click="emit('back', item.id)">{{ t('composer.takeBack') }}</button>
              <button type="button" class="textlink" @click="store.forget(item.id)">{{ t('composer.letGo') }}</button>
            </span>
            <!-- Nothing is heard of it: the user need not wait for that. -->
            <WaitLine v-else-if="item.state === 'going' && item.how === 'start' && now - item.at > WAITED" :word="t('composer.going')" back data-testid="sent-going" @back="emit('back', item.id)" />
          </BriefBubble>
        </div>
        <!-- It was sent to work, and nothing came of that yet: no turn of it has begun that could say so. -->
        <div v-if="still" class="stream__still">
          <SpeakerLine :row="row" :at="since!" live />
          <StillLine :still="still" />
        </div>
        <p v-else-if="ready && !turns.length && !waiting.length" class="stream__empty">{{ row.preset ? t('turn.nothingYet', { name: row.name }) : t('outside.talk.empty') }}</p>
      </div>
    </div>
    <Transition name="latest">
      <button v-if="behind" type="button" class="nk-btn nk-btn--secondary nk-btn--sm stream__latest" data-testid="to-latest" @click="toLatest">
        <NekoIcon :icon="iconArrowDown" class="stream__down" /><span>{{ t('turn.toLatest') }}</span>
      </button>
    </Transition>
    <!-- A reply is read out once it is whole, not word by word. -->
    <p class="stream__aloud" aria-live="polite"><span :key="aloud.of">{{ aloud.text }}</span></p>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, onUpdated, ref, watch } from 'vue'
import { useVirtualizer } from '@tanstack/vue-virtual'
import { iconArrowDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import BriefBubble from './BriefBubble.vue'
import SpeakerLine from './SpeakerLine.vue'
import StillLine from './StillLine.vue'
import TurnBlock from './TurnBlock.vue'
import WaitLine from './WaitLine.vue'
import { isBetween, isQueued } from '../journal/journal'
import type { Journal, TurnHold } from '../journal/journal'
import { stillOf } from '../journal/still'
import type { Still } from '../journal/still'
import type { BriefEntry, SessionRow } from '../journal/types'
import { useRefusals } from '../refusals'
import { useAgencyStore } from '../store'
import type { Wanted } from '../store'
import { provideChosen } from '../useChosen'
import { useNow } from '../useNow'
import { useWords } from '../words'
import { motionSuppressed } from '@/motion/runtime'

/**
 * The conversation. Only the turns near the screen are drawn. At the end it goes along with what
 * is written; scrolled up it stays where it is, and what is read in above does not move it.
 */
const props = defineProps<{ journal: Journal; row: SessionRow; taking?: boolean }>()
/** What could not be sent is wanted back in the input; or what waits for its turn. */
const emit = defineEmits<{ back: [id: number]; waiting: [entry: BriefEntry]; 'again-said': [texts: string[]] }>()
const { t } = useWords()
const store = useAgencyStore()
const chosen = provideChosen()
const describe = useRefusals()
const now = useNow()
/** How long, in seconds, something said may be on its way before that is worth a word. */
const WAITED = 2.5

const scroller = ref<HTMLElement | null>(null)
const inner = ref<HTMLElement | null>(null)
const turns = computed(() => props.journal.turns.value.filter((turn) => !isBetween(turn.id) || !turn.entries.value.every(isQueued)))
/** What stands there is said to a commission that is still in the queue. Being started, it is that no more, though no turn of it has begun. */
function isWaiting({ id, entries }: TurnHold) {
  const commission = isBetween(id) ? entries.value[0]?.commission : null
  const held = props.row.commission
  return Boolean(commission) && props.journal.queued.value.has(commission!) && (held?.id !== commission || held?.status === 'queued')
}
const ready = computed(() => props.journal.ready.value)
const unreadable = computed(() => Boolean(props.journal.failed.value) && !ready.value)
/** The last turn: a line may stand after it that belongs to none. */
const latest = computed(() => turns.value.filter((turn) => !isBetween(turn.id)).pop())
const waiting = computed(() => store.sent.filter((item) => item.session === props.journal.session && item.state !== 'back'))

// -- how long nothing is heard --------------------------------------------------------------------
/** How long, in seconds, is listened first: of a reply that is being written, the page that was just opened has not heard a word. */
const LISTENED = 10
/** From when on every word that is said comes in. Null: not now. */
const listening = ref<number | null>(null)
watch(() => ready.value && store.live, (is) => { listening.value = is ? Date.now() / 1000 : null }, { immediate: true })
/** Since when it is at work, or went on with what the user answered; null where it is not, or was not listened to for long enough to say anything of that. */
const since = computed(() => (props.row.state === 'working' && props.row.commission?.status === 'working'
  && listening.value !== null && now.value - listening.value >= LISTENED ? props.row.last_active_at : null))
/** While no turn is under way: one that is says it itself. The same as long as it says the same, or all would be drawn anew every second. */
const still = computed<Still | null>((was) => {
  const before = latest.value?.view.value
  if (since.value === null || (before && before.end === null)) return null
  // What was noted meanwhile belongs to no turn: something was heard all the same.
  const noted = turns.value.filter((turn) => isBetween(turn.id)).flatMap((turn) => turn.entries.value)
  const is = stillOf(noted, { since: Math.max(since.value, before?.endedAt ?? 0), now: now.value })
  return is && was?.minutes === is.minutes ? was : is
})

// Those there when the conversation was opened did not just come in.
let known = new Set<string>()
const isFresh = (id: string) => ready.value && known.size > 0 && !known.has(id)
watch(ready, (now) => { if (now) known = new Set(turns.value.map((turn) => turn.id)) }, { immediate: true, flush: 'sync' })

// -- which turns are drawn ------------------------------------------------------------------------
const NEAR = 4
const guess = (index: number) => {
  if (isBetween(turns.value[index]?.id ?? '')) return 46
  const outline = turns.value[index]?.outline.value
  return 150 + (outline?.steps ? 38 : 0) + (outline?.has_reply ? 120 : 0) + Math.min(120, (outline?.files_changed ?? 0) * 28)
}
const virtual = useVirtualizer(computed(() => ({
  count: turns.value.length,
  getScrollElement: () => scroller.value,
  estimateSize: guess,
  getItemKey: (index: number) => turns.value[index]!.id,
  overscan: NEAR,
})))
const items = computed(() => virtual.value.getVirtualItems())
const total = computed(() => virtual.value.getTotalSize())
const offset = computed(() => items.value[0]?.start ?? 0)
const measure = (el: unknown) => { if (el instanceof HTMLElement) virtual.value.measureElement(el) }
/**
 * A turn above the screen that comes out taller or shorter than was guessed moves what is on the
 * screen: the scroll goes along, so that nothing is seen to move. Of one partly on the screen, only
 * where its entries just took the place of its line in the table of contents: a turn that is being
 * written grows at its end, below what is read.
 */
const filled = new Set<string>()
watch(virtual, (now) => {
  now.shouldAdjustScrollPositionOnItemSizeChange = (item, _delta, instance) => {
    const top = instance.scrollOffset ?? 0
    return item.end <= top || (item.start < top && filled.delete(String(item.key)))
  }
}, { immediate: true })
/** Of the turns near the screen, those of which something is still to be read; the nearest first: the user goes up from below. */
const unread = computed(() => [...items.value].reverse().flatMap((item) => {
  const turn = turns.value[item.index]
  return turn && !turn.loaded.value && !turn.failed.value ? [turn] : []
}))
watch(unread, (now) => {
  for (const turn of now) {
    // Read again, it is on the screen already and takes nobody's place.
    const outlined = !turn.view.value.loaded
    void props.journal.ensure(turn.id).then(() => { if (outlined) filled.add(turn.id) })
  }
})

// -- going along with the end ---------------------------------------------------------------------
const follow = ref(true)
const far = ref(false)
/** Scrolled up from the end: the way back stands over the last lines, which fade out under it. */
const behind = computed(() => ready.value && !follow.value && far.value)
const drawn = ref(false)
const END = 32
/** How far down it goes. */
const endOf = (el: HTMLElement) => el.scrollHeight - el.clientHeight
/** Where it stood, and how far down it went, when either was last looked at. */
let lastTop = 0
let lastEnd = 0
function atEnd() {
  const el = scroller.value
  // Taken down, it shows nothing: neither its end.
  return Boolean(el) && endOf(el!) - el!.scrollTop <= END
}
const UP = new Set(['ArrowUp', 'PageUp', 'Home'])
const GOING = new Set([...UP, 'ArrowDown', 'PageDown', 'End', ' '])
/** They go somewhere themselves: they are not taken to what they asked for before that. */
function letGo() {
  if (store.wanted?.session === props.journal.session) store.wanted = null
}
/** Let go as the user begins to go up: the scroll glides, and what is drawn next would cut it short before it got anywhere. */
function leave(event: WheelEvent | KeyboardEvent) {
  // (With the space bar a button is pressed, where one has the keys.)
  if (!('key' in event) || (GOING.has(event.key) && !(event.key === ' ' && (event.target as Element).closest('button, summary')))) letGo()
  const up = 'key' in event ? UP.has(event.key) || (event.key === ' ' && event.shiftKey) : event.deltaY < 0 && !event.ctrlKey
  // What lies in it and is scrolled down itself (the whole output of a step) goes up first; the conversation stays.
  let el = event.target as Element | null
  while (el && el !== scroller.value && !el.scrollTop) el = el.parentElement
  if (up && el === scroller.value && el?.scrollTop) follow.value = false
}
function onScroll() {
  const el = scroller.value
  if (!el) return
  // Up it goes by the user, by whatever means, also while more is written; or by the browser, where it goes less far down
  // than before. Where that was so for a moment only, it was put right in that moment (`settle`, `glide.ts`).
  if (el.scrollTop < lastTop - .5) {
    if (endOf(el) >= lastEnd) follow.value = false
    else stick()
  } else if (el.scrollTop > lastTop && atEnd()) follow.value = true
  lastTop = el.scrollTop
  lastEnd = endOf(el)
  look()
}
function stick() {
  const el = scroller.value
  if (!el || !follow.value) return
  el.scrollTop = el.scrollHeight
  lastTop = el.scrollTop
  lastEnd = endOf(el)
}
/** After each time something is drawn, before the next: at the end again, and where that is now is known. */
function settle() {
  stick()
  look()
}
onUpdated(settle)
async function toLatest() {
  letGo()
  follow.value = true
  // Far away, the turns on the way are not worth drawing: there at once.
  stick()
  await nextTick()
  stick()
  scroller.value?.focus({ preventScroll: true })
}
let growing: ResizeObserver | null = null
onMounted(() => {
  if (typeof ResizeObserver !== 'undefined') {
    growing = new ResizeObserver(settle)
    if (inner.value) growing.observe(inner.value)
    if (scroller.value) growing.observe(scroller.value)
  }
  document.addEventListener('visibilitychange', look)
})
let frame = 0
onBeforeUnmount(() => {
  cancelAnimationFrame(frame)
  growing?.disconnect()
  document.removeEventListener('visibilitychange', look)
})
// Shown once it stands at its end: not at the top first and jumping down.
// Read before it is mounted, as it is where the page before fades out first, it waits for that.
watch([ready, scroller], async ([now, there]) => {
  if (!now || !there || drawn.value) return
  await nextTick()
  stick()
  if (!scroller.value) return
  cancelAnimationFrame(frame)
  frame = requestAnimationFrame(() => { stick(); drawn.value = true; look() })
}, { immediate: true })
watch(() => waiting.value.length, (now, before) => {
  if (now <= (before ?? 0)) return
  // What the user just said is followed, wherever the conversation was scrolled to.
  letGo()
  follow.value = true
  void nextTick(stick)
})

const whole = computed(() => latest.value?.loaded.value ?? true)
/** The end was on the screen while the window was looked at: it is read. */
function look() {
  far.value = !atEnd()
  if (!drawn.value || document.hidden || !atEnd()) return
  // The last turn may be an outline still, its reply on the way: that was not seen.
  if (!whole.value) return
  if (props.journal.last.value) store.seen(props.journal.session, props.journal.last.value)
}
watch(() => [props.journal.last.value, whole.value], () => void nextTick(settle))

/** The last turn's reply, and whose it is: the same words in the next turn are a reply of their own. */
const aloud = ref({ of: '', text: '' })
watch([() => latest.value?.id ?? '', () => {
  const view = whole.value ? latest.value?.view.value : null
  const last = view?.pieces.filter((piece) => piece.kind === 'reply').pop()
  return view?.end && last?.kind === 'reply' ? last.text : ''
}], ([of, text]) => { if (drawn.value && (text || of !== aloud.value.of)) aloud.value = { of, text } })
/** For how long a place that was gone to is kept in sight while what is around it is still being drawn. */
const FINDING_MS = 500
let glow: Animation | null = null
/**
 * Where it is by now. What waited as it was found went into the turn that began next; while nothing of that was read, it is the
 * first of its commission that goes on after it was said.
 */
function whereIs({ turn, entry, found }: Wanted) {
  const at = (is: (each: TurnHold) => boolean) => turns.value.findIndex(is)
  const named = at((each) => each.id === turn)
  if (named >= 0) return named
  const read = at((each) => each.entries.value.some((other) => other.id === entry))
  if (read >= 0 || !found) return read
  return at(({ outline: { value: outline } }) => outline?.commission === found.commission && outline.last >= found.cursor)
}
/**
 * To something that was said or done, wherever it is: its turn is drawn, the process it is in opens, and it stands a third of the
 * way down. `place` is what `store.wanted` holds, until the user is there: after every wait it is asked whether it still is that.
 * They may have asked for another place, or for the same once more, or have gone somewhere themselves (`letGo`).
 */
async function show(place: Wanted) {
  const { entry } = place
  const el = scroller.value
  // (Nor does one go on, or say that they are there, whose screen gave way to another.)
  const still = () => store.wanted === place && Boolean(el) && scroller.value === el
  const done = () => { if (still()) store.wanted = null }
  glow?.cancel()
  const turn = turns.value[whereIs(place)]
  if (!turn) return done()
  follow.value = false
  await props.journal.ensure(turn.id)
  if (!el || !still()) return
  const index = whereIs(place)
  const held = turns.value[index]
  if (!held) return done()
  const within = held.view.value.pieces.find((piece) => piece.kind === 'process' && piece.steps.some((step) => step.id === entry))
  if (within) for (const id of [within.id, `${within.id}:all`]) chosen.set(id, true)
  virtual.value.scrollToIndex(index, { align: 'start' })
  // It could not be read: to where that is said, and to the place itself once it was read after all (`again`).
  if (held.failed.value && !held.loaded.value) return
  const until = performance.now() + FINDING_MS
  let found: HTMLElement | null = null
  while (performance.now() < until) {
    await new Promise((resolve) => requestAnimationFrame(resolve))
    if (!still()) return
    const here = el.querySelector<HTMLElement>(`[data-entry~="${CSS.escape(entry)}"]`)
    if (!here) continue
    if (!found) {
      if (!motionSuppressed()) glow = here.animate([{ backgroundColor: 'var(--nk-primary-soft)' }, { backgroundColor: 'var(--nk-primary-soft)', offset: .6 }, { backgroundColor: 'transparent' }], 1800)
      // Not from under their hands, where they are writing something by now.
      if (!document.activeElement?.matches('input, textarea')) here.querySelector<HTMLElement>('.step__line')?.focus({ preventScroll: true })
    }
    found = here
    el.scrollTop += here.getBoundingClientRect().top - el.getBoundingClientRect().top - el.clientHeight / 3
  }
  done()
}
async function again(turn: string) {
  await props.journal.ensure(turn)
  const place = store.wanted
  if (place?.session === props.journal.session && turns.value[whereIs(place)]?.id === turn) void show(place)
}
defineExpose({ toLatest, show })
</script>

<style scoped>
/* Registered, so that it can go from one height to the other. */
@property --stream-fade { syntax: '<length>'; inherits: false; initial-value: 14px; }
.stream { position: relative; min-height: 0; }
.stream__scroll {
  height: 100%; overflow-y: auto; overflow-anchor: none; outline: none;
  /* What is scrolled away fades out: nothing else says that there is more. Higher where the way back stands in it. */
  --stream-fade: 14px;
  mask-image: linear-gradient(180deg, transparent 0, black 28px, black calc(100% - var(--stream-fade)), transparent calc(100% - (var(--stream-fade) - 14px) * .6));
  transition: --stream-fade var(--nk-t-base) var(--nk-ease);
}
.stream__scroll.is-behind { --stream-fade: 68px; }
.stream__inner { opacity: 0; padding: 20px 0 10px; }
.stream__inner.is-drawn { opacity: 1; transition: opacity calc(var(--nk-t-base) * .5) ease-out; }
.stream__col, .stream__sent, .stream__empty { width: min(720px, 100% - 48px); margin-inline: auto; }
.stream__still { display: grid; row-gap: 8px; width: min(720px, 100% - 48px); margin-inline: auto; padding-bottom: 26px; }
.stream__still > .still { margin-inline-start: 44px; }
.stream__col { position: relative; }
.stream__turns { position: absolute; inset: 0 0 auto; }
.stream__sent { display: grid; row-gap: 12px; padding-bottom: 20px; }
.stream__lost { display: flex; gap: 12px; color: var(--nk-danger); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.stream__empty { padding: 24vh 0 0; text-align: center; color: var(--nk-ink-3); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.stream__empty--bad { padding-bottom: 24px; }
.stream__latest { position: absolute; right: max(24px, calc((100% - 720px) / 2)); bottom: 10px; z-index: 2; background: var(--nk-surface-solid); box-shadow: var(--nk-shadow-1); }
.stream__down { width: 14px; height: 14px; stroke-width: 2; }
.stream__aloud { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.textlink { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; }
.textlink:hover { text-decoration: underline; text-underline-offset: 3px; }
.latest-enter-active, .latest-leave-active { transition: opacity var(--nk-t-base) var(--nk-ease); }
.latest-enter-from, .latest-leave-to { opacity: 0; }
@media (prefers-reduced-motion: reduce) { .stream__scroll, .stream__inner.is-drawn, .latest-enter-active, .latest-leave-active { transition: none; } }
</style>
