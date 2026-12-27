<template>
  <!-- A long page with its own navigation: the parts' names in a column on the left, the page on the
       right. In a narrow window the names become one row above the page. -->
  <div ref="root" class="nav-page" :class="{ 'nav-page--headed': !!$slots.before || !!$slots.head }" :style="{ '--nav-offset': `${offset}px` }">
    <div v-if="$slots.before || $slots.head" class="nav-page__before"><slot name="before" /></div>
    <div v-if="$slots.head" class="nav-page__head"><slot name="head" /></div>
    <div class="nav-page__side">
      <nav v-show="visible.length > 1" ref="nav" class="page-nav" :class="{ 'page-nav--more': moreAside }" :aria-label="label" @scroll.passive="noteMore">
        <ul class="page-nav__list">
          <li v-for="item in items" v-show="isVisible(item.id)" :key="item.id" class="page-nav__item">
            <button
              type="button"
              class="page-nav__btn"
              :class="{ 'is-current': item.id === current, 'is-parent': isParent(item) }"
              :aria-current="item.id === current ? 'location' : undefined"
              :data-nav="item.id"
              @click="jumpTo(item.id)"
            ><span class="page-nav__name" @pointerenter="titleWhenCut">{{ item.label }}</span></button>
            <ul v-if="item.subs?.length" class="page-nav__sub">
              <li v-for="sub in item.subs" v-show="isVisible(sub.id)" :key="sub.id">
                <button
                  type="button"
                  class="page-nav__btn page-nav__btn--sub"
                  :class="{ 'is-current': sub.id === current }"
                  :aria-current="sub.id === current ? 'location' : undefined"
                  :data-nav="sub.id"
                  @click="jumpTo(sub.id)"
                ><span class="page-nav__name" @pointerenter="titleWhenCut">{{ sub.label }}</span></button>
              </li>
            </ul>
          </li>
        </ul>
        <span ref="ink" class="page-nav__ink" aria-hidden="true" />
      </nav>
    </div>
    <div ref="main" class="nav-page__main"><slot /></div>
  </div>
</template>

<script setup lang="ts">
/**
 * Navigation inside one long page. An item names a part of the page and finds it by `target` (a CSS
 * selector inside this component; `#id` of the item by default). The current one follows the scroll
 * of the window's main area; choosing one scrolls there, clear of whatever sticks to the top
 * (`offset`, px), and keeps it lit until the user scrolls on. A part that is not shown (a section the
 * page leaves out, a group a search emptied) is left out here too.
 *
 * `jumpTo(id)` from the page itself: a link that names a part. While nothing was scrolled since, the
 * part is kept in place as what is above it finishes loading.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { titleWhenCut } from '@/utils/cutTitle'

export interface NavPageItem {
  id: string
  label: string
  /** CSS selector of the part, inside the page. */
  target?: string
  subs?: readonly Omit<NavPageItem, 'subs'>[]
}

const props = withDefaults(defineProps<{
  items: readonly NavPageItem[]
  label: string
  /** Height (px) of what else sticks to the top of the page. */
  offset?: number
  /** The page is on its way out (it fades while the next one is already under it): it moves nothing any more. */
  frozen?: boolean
}>(), { offset: 0, frozen: false })

const emit = defineEmits<{ jump: [id: string] }>()

const root = ref<HTMLElement | null>(null)
const main = ref<HTMLElement | null>(null)
const nav = ref<HTMLElement | null>(null)
const ink = ref<HTMLElement | null>(null)
const current = ref<string | null>(null)
const visible = ref<string[]>([])
/** The row above the page (a narrow window) goes on past its right end. */
const moreAside = ref(false)
let scroller: HTMLElement | null = null
/** The part just chosen: it stays the current one until the user scrolls on. */
let pinned: string | null = null
let frame = 0

const flat = computed(() => props.items.flatMap((item) => [item, ...(item.subs ?? [])] as NavPageItem[]))
const isVisible = (id: string) => visible.value.includes(id)
const isParent = (item: NavPageItem) => !!item.subs?.some((sub) => sub.id === current.value)
const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true

function targetOf(id: string): HTMLElement | null {
  const item = flat.value.find((entry) => entry.id === id)
  return item ? main.value?.querySelector<HTMLElement>(item.target ?? `#${CSS.escape(item.id)}`) ?? null : null
}

const isRow = () => {
  const list = nav.value?.querySelector('.page-nav__list')
  return !!list && getComputedStyle(list).display === 'flex'
}
/** Where a part's top comes to rest, from the top of the main area. */
function restLine() {
  return props.offset + (isRow() ? (nav.value?.offsetHeight ?? 0) + 16 : 20)
}
/** Where an element is, from the top of the main area; the page itself scrolls where there is none, and its box moves with that. */
const topOf = (element: HTMLElement) => element.getBoundingClientRect().top - (scroller && scroller !== document.scrollingElement ? scroller.getBoundingClientRect().top : 0)

function update() {
  if (props.frozen || !root.value?.isConnected || !scroller) return
  const shown = flat.value.filter((item) => (targetOf(item.id)?.getClientRects().length ?? 0) > 0).map((item) => item.id)
  if (shown.join('\n') !== visible.value.join('\n')) visible.value = shown
  if (!shown.length) {
    current.value = null
  } else if (pinned && shown.includes(pinned)) {
    current.value = pinned
  } else {
    // A part counts as reached a little before its head touches the top; the last one, at the very end.
    const line = restLine() + Math.min(120, scroller.clientHeight * 0.15)
    let at = shown[0]!
    for (const id of shown) if (topOf(targetOf(id)!) <= line) at = id
    if (scroller.scrollTop > 0 && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2) at = shown[shown.length - 1]!
    current.value = at
  }
  void nextTick(placeInk)
}

function noteMore() {
  const bar = nav.value
  moreAside.value = !!bar && bar.scrollLeft + bar.clientWidth < bar.scrollWidth - 2
}

function placeInk() {
  noteMore()
  const line = ink.value
  const bar = nav.value
  if (!line || !bar) return
  const now = bar.querySelector<HTMLElement>('.page-nav__btn.is-current')
  if (!now) {
    line.style.opacity = '0'
    return
  }
  const row = isRow()
  // One row has no second level: the line goes under the part the group belongs to.
  const button = row && now.classList.contains('page-nav__btn--sub')
    ? bar.querySelector<HTMLElement>('.page-nav__btn.is-parent') ?? now
    : now
  const first = line.style.opacity === '' && !line.style.transform
  if (first) line.style.transition = 'none'
  line.style.opacity = '1'
  const outer = bar.getBoundingClientRect()
  const box = button.getBoundingClientRect()
  if (row) {
    line.style.transform = `translate(${box.left - outer.left + bar.scrollLeft}px, 0)`
    line.style.width = `${box.width}px`
    line.style.height = ''
    if (box.left < outer.left || box.right > outer.right) {
      bar.scrollTo({ left: button.offsetLeft - 24, behavior: reducedMotion() ? 'auto' : 'smooth' })
    }
  } else {
    line.style.transform = `translate(0, ${box.top - outer.top + bar.scrollTop}px)`
    line.style.height = `${box.height}px`
    line.style.width = ''
  }
  if (first) {
    void line.offsetWidth
    line.style.transition = ''
  }
}

function schedule() {
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    update()
  })
}

function scrollTo(id: string, behavior: ScrollBehavior) {
  const target = targetOf(id)
  if (!target || !scroller) return false
  scroller.scrollTo({ top: Math.max(0, scroller.scrollTop + topOf(target) - restLine() + 4), behavior })
  return true
}

/** Scrolls to a part. `instant`: without the movement (a link that opened the page). */
function jumpTo(id: string, options: { instant?: boolean } = {}): boolean {
  if (!scrollTo(id, options.instant || reducedMotion() ? 'auto' : 'smooth')) return false
  pinned = id
  emit('jump', id)
  update()
  return true
}

/** Pressing one of the names here chooses another part; anything else (scrolling over the names
 * included: it goes on to the page) is the user moving on. */
function choosing(event: Event) {
  if (!(event.target instanceof Node) || !nav.value?.contains(event.target)) return false
  return event.type === 'pointerdown' || (event instanceof KeyboardEvent && (event.key === 'Enter' || event.key === ' '))
}

function unpin(event: Event) {
  if (!pinned || choosing(event)) return
  pinned = null
  schedule()
}

let resized: ResizeObserver | null = null
const UNPIN = ['wheel', 'touchmove', 'keydown', 'pointerdown'] as const
onMounted(() => {
  // A page may scroll in a part of its own (marked so) rather than in the window's main area.
  scroller = root.value?.closest<HTMLElement>('[data-page-scroll], .app-main') ?? (document.scrollingElement as HTMLElement | null)
  ;(scroller === document.scrollingElement ? window : scroller)?.addEventListener('scroll', schedule, { passive: true })
  window.addEventListener('resize', schedule)
  for (const type of UNPIN) window.addEventListener(type, unpin, { capture: true, passive: true })
  if (typeof ResizeObserver === 'function' && main.value) {
    // What is above a part that was jumped to may still be loading: keep the part where it was put.
    resized = new ResizeObserver(() => {
      if (pinned && !props.frozen) scrollTo(pinned, 'auto')
      schedule()
    })
    resized.observe(main.value)
  }
  schedule()
})
onBeforeUnmount(() => {
  ;(scroller === document.scrollingElement ? window : scroller)?.removeEventListener('scroll', schedule)
  window.removeEventListener('resize', schedule)
  for (const type of UNPIN) window.removeEventListener(type, unpin, { capture: true })
  resized?.disconnect()
  if (frame) cancelAnimationFrame(frame)
})
watch(() => flat.value.map((item) => `${item.id}:${item.label}`).join('\n'), () => { void nextTick(schedule) })

defineExpose({ jumpTo, refresh: schedule })
</script>

<style scoped>
.nav-page { --nav-w: 180px; --nav-gap: var(--nk-s-10); display: grid; grid-template-columns: var(--nav-w) minmax(0, 760px); column-gap: var(--nav-gap); align-items: start; }
.nav-page__side { grid-column: 1; align-self: stretch; min-width: 0; }
/* Room for the longer names: the column reaches into the space beside it, and the page stays where it is. */
.nav-page__side { margin-inline-end: -28px; }
.nav-page__main { grid-column: 2; min-width: 0; }
.nav-page--headed > .nav-page__before { grid-column: 1; grid-row: 1; min-width: 0; }
.nav-page--headed > .nav-page__head { grid-column: 2; grid-row: 1; min-width: 0; }
.nav-page--headed > .nav-page__side, .nav-page--headed > .nav-page__main { grid-row: 2; }

/* Plain words with a thin line sliding along them: lighter than the sidebar, no capsules.
   A name too long for the column takes two lines, set closer together than the names are; past the second it ends
   in an ellipsis, with the whole of it in its title. */
.page-nav { position: sticky; top: calc(var(--nav-offset) + var(--nk-s-6)); max-height: calc(100vh - var(--header-height) - var(--nav-offset) - var(--nk-s-10)); overflow: hidden auto; scrollbar-width: none; }
.page-nav__list, .page-nav__sub { margin: 0; padding: 0; list-style: none; }
.page-nav__list { box-shadow: inset var(--nk-stroke) 0 0 var(--nk-line); }
.page-nav__btn {
  display: block; width: 100%; box-sizing: border-box; margin: 0; padding: calc(7.5px + .075em) 4px calc(6.5px + .075em) 18px; border: 0; background: none; cursor: pointer; text-align: left;
  color: var(--nk-ink-2); font: var(--nk-fw-text) var(--nk-fs-md) / 1.25 var(--nk-font); letter-spacing: calc(var(--nk-ls, 1) * .1em);
  border-radius: 0 var(--nk-r-row) var(--nk-r-row) 0; transition: color var(--nk-t-fast) var(--nk-ease);
}
.page-nav__name { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.page-nav__name:lang(ja) { word-break: auto-phrase; }
.page-nav__name:lang(ko) { word-break: keep-all; }
.page-nav__btn:not(:lang(zh), .page-nav__btn--sub) { padding-left: 14px; }
.page-nav__btn--sub { padding: calc(5px + .15em) 4px calc(5px + .15em) 32px; color: var(--nk-ink-3); font: var(--nk-type-hint); line-height: 1.25; letter-spacing: var(--nk-type-hint-track); }
.page-nav__btn:hover, .page-nav__btn.is-parent { color: var(--nk-ink); }
.page-nav__btn.is-current { color: var(--nk-primary-ink); font-weight: 500; }
.page-nav__btn:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: -2px; }
.page-nav__ink {
  position: absolute; left: 0; top: 0; width: var(--nk-stroke); height: 0; border-radius: var(--nk-r-pill); background: var(--nk-primary); pointer-events: none;
  transition: transform var(--nk-t-base) var(--nk-ease), height var(--nk-t-base) var(--nk-ease), width var(--nk-t-base) var(--nk-ease);
}

@media (max-width: 1180px) {
  .nav-page { --nav-w: 160px; --nav-gap: var(--nk-s-8); }
  .nav-page__side { margin-inline-end: -24px; }
}
/* Narrow: one row above the page that scrolls sideways and sticks to the top. */
@media (max-width: 999px) {
  .nav-page { display: flex; flex-direction: column; align-items: stretch; }
  .nav-page__side { display: contents; }
  .page-nav {
    top: calc(var(--nav-offset) + 8px); z-index: 2; margin: 0 0 var(--nk-s-4); padding: 0 var(--nk-s-3); max-height: none; overflow: auto hidden; flex: none;
    background: var(--nk-surface-solid); border-radius: var(--nk-r-ctl); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
  }
  .page-nav { display: flex; }
  .page-nav__list { display: flex; flex: none; box-shadow: none; }
  /* The row goes on: its end fades out. */
  .page-nav--more::after { content: ""; position: sticky; right: calc(-1 * var(--nk-s-3)); flex: none; width: 48px; margin-inline-start: -48px; background: linear-gradient(90deg, transparent, var(--nk-surface-solid)); pointer-events: none; }
  .page-nav__sub { display: none; }
  .page-nav__btn { width: auto; padding: 14px; line-height: 1.4; border-radius: var(--nk-r-row); }
  .page-nav__name { display: block; white-space: nowrap; }
  .page-nav__ink { top: auto; bottom: 0; height: var(--nk-stroke); width: 0; }
}
@media (prefers-reduced-motion: reduce) { .page-nav__ink, .page-nav__btn { transition: none; } }
</style>
