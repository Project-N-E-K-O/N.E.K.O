<template>
  <!-- A long page: the list of its parts on the left (it stays in sight, the part being read is marked),
       the page itself on the right. In a narrow window the list is one row over the page. -->
  <div ref="root" class="nav-page">
    <div class="nav-page__side">
      <nav ref="bar" class="page-nav" :class="{ 'page-nav--more': moreAside }" :aria-label="label" @scroll.passive="noteMore">
        <ul class="page-nav__list">
          <li v-for="item in items" :key="item.id" :hidden="gone.has(item.id)">
            <button
              type="button"
              class="page-nav__btn"
              :class="{ 'is-current': item.id === current, 'is-parent': parentOf(current) === item.id }"
              :aria-current="item.id === current ? 'location' : undefined"
              :data-nav="item.id"
              @click="jumpTo(item.id)"
            >{{ item.label }}</button>
            <ul v-if="item.subs?.length" class="page-nav__sub">
              <li v-for="sub in item.subs" :key="sub.id" :hidden="gone.has(sub.id)">
                <button
                  type="button"
                  class="page-nav__btn page-nav__btn--sub"
                  :class="{ 'is-current': sub.id === current }"
                  :aria-current="sub.id === current ? 'location' : undefined"
                  :data-nav="sub.id"
                  @click="jumpTo(sub.id)"
                >{{ sub.label }}</button>
              </li>
            </ul>
          </li>
        </ul>
        <!-- One thin line beside (under) the current part, sliding from the old one to the new one. -->
        <span ref="ink" class="page-nav__ink" aria-hidden="true" />
      </nav>
    </div>
    <div ref="body" class="nav-page__body"><slot /></div>
  </div>
</template>

<script setup lang="ts">
/**
 * The parts are found in the page by their ids (`item.id` is the id of the part's element). One that
 * is not there, or hidden, is left out of the list; call `refresh()` after showing or hiding one.
 *
 * The page scrolls in whatever scrolls around it (the console's main area), found from where it sits.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

export interface NavPagePart { id: string; label: string; subs?: readonly { id: string; label: string }[] }

const props = withDefaults(defineProps<{
  items: readonly NavPagePart[]
  /** What a screen reader calls the list. */
  label: string
  /** Height of something of the page's own that stays at the top while it scrolls (a thin bar), in px. */
  extraTop?: number
  /** The page is on its way out: it neither scrolls nor marks another part any more. */
  frozen?: boolean
}>(), { extraTop: 0, frozen: false })

const root = ref<HTMLElement | null>(null)
const bar = ref<HTMLElement | null>(null)
const ink = ref<HTMLElement | null>(null)
const body = ref<HTMLElement | null>(null)
const current = ref<string | null>(null)
/** The row over the page (a narrow window) goes on past its right end. */
const moreAside = ref(false)
/** Parts that are not in the page now. */
const gone = reactive(new Set<string>())

const all = computed(() => props.items.flatMap((item) => [
  { id: item.id, parent: null as string | null },
  ...(item.subs ?? []).map((sub) => ({ id: sub.id, parent: item.id as string | null })),
]))
const parentOf = (id: string | null) => all.value.find((entry) => entry.id === id)?.parent ?? null

const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true
/** The list is one row over the page (the same width as in the style below). */
const isRow = () => window.matchMedia?.('(max-width: 999px)').matches === true
const part = (id: string) => body.value?.querySelector<HTMLElement>(`#${CSS.escape(id)}`) ?? null

let scroller: HTMLElement | null = null
function findScroller(): HTMLElement {
  for (let el = root.value?.parentElement; el; el = el.parentElement) {
    const overflow = getComputedStyle(el).overflowY
    if (overflow === 'auto' || overflow === 'scroll') return el
  }
  return document.documentElement
}
const scrollerTop = () => (scroller === document.documentElement ? 0 : scroller!.getBoundingClientRect().top)

/** How far below the top of what scrolls a part's head comes to rest: under what stays there. */
function restLine() {
  return isRow() ? props.extraTop + (bar.value?.offsetHeight ?? 0) + 8 : props.extraTop + 20
}

/** The part that was asked for stays marked until the person scrolls on their own (the last parts of a
 * page never reach its top). `held`: until then, the page also stays at that part while what is above it
 * is still loading in. */
let pinned: string | null = null
let held = false

function scrollToPart(id: string, smooth: boolean) {
  const target = part(id)
  if (!target || !scroller) return
  const top = target.getBoundingClientRect().top - scrollerTop() + scroller.scrollTop - restLine()
  scroller.scrollTo({ top: Math.max(0, top), behavior: smooth && !reducedMotion() ? 'smooth' : 'auto' })
}

/** Go to a part. `instant`: at once, staying there while the page is still loading in (a link to it). */
function jumpTo(id: string, { instant = false }: { instant?: boolean } = {}) {
  if (!scroller) scroller = findScroller()
  if (!part(id)) return
  pinned = id
  held = instant
  scrollToPart(id, !instant)
  update()
}

function letGo(event: Event) {
  if (!pinned || (event.target instanceof Node && bar.value?.contains(event.target))) return
  pinned = null
  held = false
  schedule()
}

function isShown(id: string) {
  const el = part(id)
  return !!el && !el.closest('[hidden]') && getComputedStyle(el).display !== 'none'
}

function update() {
  if (props.frozen || !root.value?.isConnected) return
  for (const entry of all.value) {
    if (isShown(entry.id)) gone.delete(entry.id)
    else gone.add(entry.id)
  }
  const shown = all.value.filter((entry) => !gone.has(entry.id) && !(entry.parent && gone.has(entry.parent)))
  let at = shown[0]?.id ?? null
  if (pinned && shown.some((entry) => entry.id === pinned)) at = pinned
  else if (scroller) {
    // A part counts as reached a little before its head comes to rest.
    const line = scrollerTop() + restLine() + Math.min(120, scroller.clientHeight * 0.15)
    for (const entry of shown) if (part(entry.id)!.getBoundingClientRect().top <= line) at = entry.id
    const room = scroller.scrollHeight - scroller.clientHeight
    if (room > 2 && scroller.scrollTop >= room - 2) at = shown.at(-1)?.id ?? at
  }
  if (at !== current.value) current.value = at
  void nextTick(placeInk)
}

function noteMore() {
  const nav = bar.value
  moreAside.value = !!nav && nav.scrollLeft + nav.clientWidth < nav.scrollWidth - 2
}

function placeInk() {
  noteMore()
  const line = ink.value
  const nav = bar.value
  if (!line || !nav) return
  const row = isRow()
  const id = row ? parentOf(current.value) ?? current.value : current.value
  const button = id ? nav.querySelector<HTMLElement>(`[data-nav="${CSS.escape(id)}"]`) : null
  if (!button) {
    line.style.opacity = '0'
    return
  }
  const box = button.getBoundingClientRect()
  const frame = nav.getBoundingClientRect()
  line.style.opacity = ''
  if (row) {
    line.style.transform = `translate(${box.left - frame.left + nav.scrollLeft}px, 0)`
    line.style.width = `${box.width}px`
    line.style.height = ''
    // A row wider than the page scrolls sideways: the current part is kept in sight.
    if (box.left < frame.left || box.right > frame.right) {
      nav.scrollTo({ left: Math.max(0, box.left - frame.left + nav.scrollLeft - 24), behavior: reducedMotion() ? 'auto' : 'smooth' })
    }
  } else {
    line.style.transform = `translate(0, ${box.top - frame.top + nav.scrollTop}px)`
    line.style.height = `${box.height}px`
    line.style.width = ''
  }
}

let frame = 0
function schedule() {
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    update()
  })
}

const LET_GO = ['wheel', 'touchstart', 'keydown', 'pointerdown'] as const
let grown: ResizeObserver | null = null
onMounted(() => {
  scroller = findScroller()
  const scrolls: EventTarget = scroller === document.documentElement ? window : scroller
  scrolls.addEventListener('scroll', schedule, { passive: true })
  window.addEventListener('resize', schedule)
  for (const type of LET_GO) window.addEventListener(type, letGo, { capture: true, passive: true })
  if (typeof ResizeObserver === 'function' && body.value) {
    grown = new ResizeObserver(() => {
      if (!props.frozen && held && pinned) scrollToPart(pinned, false)
      schedule()
    })
    grown.observe(body.value)
  }
  update()
})
onBeforeUnmount(() => {
  if (scroller) (scroller === document.documentElement ? window : scroller).removeEventListener('scroll', schedule)
  window.removeEventListener('resize', schedule)
  for (const type of LET_GO) window.removeEventListener(type, letGo, { capture: true })
  grown?.disconnect()
  if (frame) cancelAnimationFrame(frame)
})
watch(() => props.items, () => { void nextTick(update) })

defineExpose({ jumpTo, refresh: () => void nextTick(update) })
</script>

<style scoped>
.nav-page { --page-nav-w: 180px; --page-nav-gap: var(--nk-s-10); display: grid; grid-template-columns: var(--page-nav-w) minmax(0, 760px); gap: var(--page-nav-gap); align-items: start; }
.nav-page__side { align-self: stretch; }
.nav-page__body { min-width: 0; padding-bottom: var(--nk-s-8); }

/* Words and one thin line: a step quieter than the sidebar (no icons, no lit pill). */
.page-nav { position: sticky; top: var(--nk-s-6); max-height: calc(100vh - var(--header-height) - 2 * var(--nk-s-6)); overflow: hidden auto; scrollbar-width: none; }
.page-nav__list, .page-nav__sub { margin: 0; padding: 0; list-style: none; }
.page-nav__list { box-shadow: inset var(--nk-stroke) 0 0 var(--nk-line); }
.page-nav li[hidden] { display: none; }
.page-nav__btn {
  display: block; width: 100%; box-sizing: border-box; margin: 0; padding: 7px 8px 7px 18px; border: 0; background: none; cursor: pointer; text-align: left;
  color: var(--nk-ink-2); font: var(--nk-fw-text) var(--nk-fs-md)/1.4 var(--nk-font); letter-spacing: calc(var(--nk-ls, 1) * .1em);
  border-radius: 0 var(--nk-r-row) var(--nk-r-row) 0; transition: color var(--nk-t-fast) var(--nk-ease);
}
.page-nav__btn--sub { padding: 5px 8px 5px 32px; color: var(--nk-ink-3); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.page-nav__btn:hover, .page-nav__btn.is-parent { color: var(--nk-ink); }
.page-nav__btn.is-current { color: var(--nk-primary-ink); font-weight: 500; }
.page-nav__btn:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: -2px; }
.page-nav__ink {
  position: absolute; left: 0; top: 0; width: var(--nk-stroke); height: 0; border-radius: var(--nk-r-pill); background: var(--nk-primary); pointer-events: none;
  transition: transform var(--nk-t-base) var(--nk-ease), height var(--nk-t-base) var(--nk-ease), width var(--nk-t-base) var(--nk-ease);
}

@media (max-width: 1180px) {
  .nav-page { --page-nav-w: 160px; --page-nav-gap: var(--nk-s-8); }
}
/* One row over the page, kept at the top while it scrolls (`isRow` above goes by the same width). */
@media (max-width: 999px) {
  .nav-page { display: flex; flex-direction: column; align-items: stretch; gap: 0; }
  .nav-page__side { display: contents; }
  .page-nav {
    top: 0; z-index: 2; margin: 0 0 var(--nk-s-4); padding: 0 var(--nk-s-3); overflow: auto hidden; max-height: none;
    background: var(--nk-surface-solid); border-radius: var(--nk-r-ctl); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
  }
  .page-nav { display: flex; }
  .page-nav__list { display: flex; flex: none; box-shadow: none; }
  /* The row goes on: its end fades out. */
  .page-nav--more::after { content: ""; position: sticky; right: calc(-1 * var(--nk-s-3)); flex: none; width: 48px; margin-inline-start: -48px; background: linear-gradient(90deg, transparent, var(--nk-surface-solid)); pointer-events: none; }
  .page-nav__sub { display: none; }
  .page-nav__btn { padding: 14px; white-space: nowrap; border-radius: var(--nk-r-row); }
  .page-nav__ink { top: auto; bottom: 0; height: var(--nk-stroke); width: 0; }
}
@media (prefers-reduced-motion: reduce) { .page-nav__ink, .page-nav__btn { transition: none; } }
</style>
