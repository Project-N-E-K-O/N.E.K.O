<template>
  <div class="stream">
    <div ref="scroller" class="stream__scroll" :class="{ 'is-behind': behind }" tabindex="-1" data-testid="talk" @scroll.passive="onScroll">
      <div ref="inner" class="stream__inner" :class="{ 'is-drawn': drawn }">
        <div class="stream__col" :style="{ height: `${total}px` }">
          <div class="stream__turns" :style="{ transform: `translateY(${offset}px)` }">
            <div v-for="item in items" :key="String(item.key)" :ref="measure" :data-index="item.index">
              <TurnBlock
                :hold="turns[item.index]!" :row="row" :latest="item.index === turns.length - 1" :fresh="isFresh(turns[item.index]!.id)"
                @again="journal.ensure(turns[item.index]!.id)"
              />
            </div>
          </div>
        </div>
        <!-- What was said and is not among the entries yet. -->
        <div v-if="waiting.length" class="stream__sent">
          <BriefBubble v-for="item in waiting" :key="item.id" :from="t('turn.you')" time="" :text="item.text" :state="item.state === 'failed' ? 'failed' : null" fresh>
            <span v-if="item.state === 'failed'" class="stream__lost">
              {{ describe(item.failure) }}
              <button type="button" class="textlink" @click="store.sayAgain(item.id)">{{ t('composer.sendAgain') }}</button>
              <button type="button" class="textlink" @click="store.forget(item.id)">{{ t('composer.letGo') }}</button>
            </span>
          </BriefBubble>
        </div>
        <p v-if="ready && !turns.length && !waiting.length" class="stream__empty">{{ t('turn.nothingYet', { name: row.name }) }}</p>
      </div>
    </div>
    <p v-if="journal.failed.value && !ready" class="stream__empty stream__empty--bad" role="status">
      {{ describe(journal.failed.value) }}
      <button type="button" class="textlink" @click="journal.load()">{{ t('turn.readAgain') }}</button>
    </p>
    <Transition name="latest">
      <button v-if="behind" type="button" class="nk-btn nk-btn--secondary nk-btn--sm stream__latest" data-testid="to-latest" @click="toLatest">
        <NekoIcon :icon="iconArrowDown" class="stream__down" /><span>{{ t('turn.toLatest') }}</span>
      </button>
    </Transition>
    <!-- A reply is read out once it is whole, not word by word. -->
    <p class="stream__aloud" aria-live="polite">{{ aloud }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useVirtualizer } from '@tanstack/vue-virtual'
import { iconArrowDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { describeConsoleError } from '@/components/power/powerFormat'
import BriefBubble from './BriefBubble.vue'
import TurnBlock from './TurnBlock.vue'
import { isBetween } from '../journal/journal'
import type { Journal } from '../journal/journal'
import type { SessionRow } from '../journal/types'
import { useAgencyStore } from '../store'
import { provideChosen } from '../useChosen'
import { useWords } from '../words'

/**
 * The conversation. Only the turns near the screen are drawn. At the end it goes along with what
 * is written; scrolled up it stays where it is, and what is read in above does not move it.
 */
const props = defineProps<{ journal: Journal; row: SessionRow }>()
const { t } = useWords()
const { t: tt, te } = useI18n()
const store = useAgencyStore()
provideChosen()
const describe = (failure: unknown) => describeConsoleError(failure, tt, te)

const scroller = ref<HTMLElement | null>(null)
const inner = ref<HTMLElement | null>(null)
const turns = computed(() => props.journal.turns.value)
const ready = computed(() => props.journal.ready.value)
const waiting = computed(() => store.sent.filter((item) => item.session === props.journal.session))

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

/**
 * What stands between two turns is in no table of contents: it comes with the entries, above what is
 * on the screen. Its place is made without moving anything: what was at the top stays there.
 */
let anchor: { key: string; index: number; start: number } | null = null
function hold() {
  const el = scroller.value
  if (!el || follow.value) { anchor = null; return }
  const at = anchor ? turns.value.findIndex((turn) => turn.id === anchor!.key) : -1
  if (anchor && at >= 0 && at !== anchor.index) {
    const moved = (virtual.value.measurementsCache[at]?.start ?? anchor.start) - anchor.start
    if (moved) {
      el.scrollTop += moved
      lastTop = el.scrollTop
    }
  }
  const top = el.scrollTop
  const first = items.value.find((item) => item.end > top)
  anchor = first ? { key: String(first.key), index: first.index, start: first.start } : null
}
watch([items, turns], hold, { flush: 'post' })

// -- going along with the end ---------------------------------------------------------------------
const follow = ref(true)
/** Scrolled up from the end: the way back stands over the last lines, which fade out under it. */
const behind = computed(() => ready.value && !follow.value)
const drawn = ref(false)
const END = 32
let lastTop = 0
let lastHeight = 0
/** When the user last did something that scrolls: a wheel, a finger, a key, something dragged. */
let handAt = -Infinity
const HAND_MS = 400
const KEYS = new Set(['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', 'Tab', ' '])
function hand(event: Event) {
  if (event.type === 'pointermove' ? (event as PointerEvent).buttons : event.type !== 'keydown' || KEYS.has((event as KeyboardEvent).key)) handAt = performance.now()
}
const HANDS = ['wheel', 'touchmove', 'keydown', 'pointermove'] as const
function atEnd() {
  const el = scroller.value
  // Taken down, it shows nothing: neither its end.
  return Boolean(el) && el!.scrollHeight - el!.scrollTop - el!.clientHeight <= END
}
function onScroll() {
  const el = scroller.value
  if (!el) return
  // What is drawn got lower and at once higher again: the browser moved it up by itself, and nobody left the end.
  const moved = el.scrollHeight !== lastHeight && performance.now() - handAt > HAND_MS
  lastHeight = el.scrollHeight
  if (atEnd()) follow.value = true
  else if (el.scrollTop < lastTop - 1) {
    if (follow.value && moved) stick()
    else follow.value = false
  }
  lastTop = el.scrollTop
  hold()
  look()
}
function stick() {
  const el = scroller.value
  if (!el || !follow.value) return
  el.scrollTop = el.scrollHeight
  lastTop = el.scrollTop
  lastHeight = el.scrollHeight
}
async function toLatest() {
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
    growing = new ResizeObserver(() => { stick(); look() })
    if (inner.value) growing.observe(inner.value)
    if (scroller.value) growing.observe(scroller.value)
  }
  document.addEventListener('visibilitychange', look)
  for (const name of HANDS) window.addEventListener(name, hand, { capture: true, passive: true })
})
let frame = 0
onBeforeUnmount(() => {
  cancelAnimationFrame(frame)
  growing?.disconnect()
  document.removeEventListener('visibilitychange', look)
  for (const name of HANDS) window.removeEventListener(name, hand, { capture: true })
})
// Shown once it stands at its end: not at the top first and jumping down.
watch(ready, async (now) => {
  if (!now) return
  await nextTick()
  stick()
  if (!scroller.value) return
  frame = requestAnimationFrame(() => { stick(); drawn.value = true; look() })
}, { immediate: true })
watch(() => waiting.value.length, (now, before) => {
  if (now <= (before ?? 0)) return
  // What the user just said is followed, wherever the conversation was scrolled to.
  follow.value = true
  void nextTick(stick)
})

const whole = computed(() => turns.value[turns.value.length - 1]?.loaded.value ?? true)
/** The end was on the screen while the window was looked at: it is read. */
function look() {
  if (!drawn.value || document.hidden || !atEnd()) return
  // The last turn may be an outline still, its reply on the way: that was not seen.
  if (!whole.value) return
  // How a turn ended is a row of its own, later than any entry that is drawn: the session's end counts as well, once what the list says is here too.
  const last = Math.max(props.journal.last(), props.journal.reached.value)
  if (last) store.seen(props.journal.session, last)
}
watch(() => props.journal.turns.value[props.journal.turns.value.length - 1]?.entries.value, () => void nextTick(look))
watch(() => [props.row.cursor, props.row.unread, props.journal.reached.value, whole.value], () => void nextTick(look))

const aloud = ref('')
watch(() => {
  const view = turns.value[turns.value.length - 1]?.view.value
  const last = view?.pieces.filter((piece) => piece.kind === 'reply').pop()
  return view?.end && last?.kind === 'reply' ? last.text : ''
}, (text, before) => { if (drawn.value && text && text !== before) aloud.value = text })
defineExpose({ toLatest })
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
.stream__col { position: relative; }
.stream__turns { position: absolute; inset: 0 0 auto; }
.stream__sent { display: grid; row-gap: 12px; padding-bottom: 20px; }
.stream__lost { display: flex; gap: 12px; color: var(--nk-danger); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.stream__empty { padding: 24vh 0 0; text-align: center; color: var(--nk-ink-3); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.stream__empty--bad { position: absolute; inset: 0 0 auto; }
.stream__latest { position: absolute; right: max(24px, calc((100% - 720px) / 2)); bottom: 10px; z-index: 2; background: var(--nk-surface-solid); box-shadow: var(--nk-shadow-1); }
.stream__down { width: 14px; height: 14px; stroke-width: 2; }
.stream__aloud { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.textlink { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; }
.textlink:hover { text-decoration: underline; text-underline-offset: 3px; }
.latest-enter-active, .latest-leave-active { transition: opacity var(--nk-t-base) var(--nk-ease); }
.latest-enter-from, .latest-leave-to { opacity: 0; }
@media (prefers-reduced-motion: reduce) { .stream__scroll, .stream__inner.is-drawn, .latest-enter-active, .latest-leave-active { transition: none; } }
</style>
