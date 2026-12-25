<template>
  <div
    ref="world" class="cc" :class="{ 'is-ready': ready, 'is-replaying': replaying, 'is-holding': !!heldId || gateShown }" :style="{ height: `${height}px` }"
    role="group" :aria-label="t('power.colony.canvas')" data-testid="colony-field"
  >
    <!-- The ground: a beam through the window and a few patches of light by day, a few stars by night. Drawn, not moving. -->
    <div class="cc-env" aria-hidden="true">
      <i class="cc-beam" /><i class="cc-spot cc-spot--1" /><i class="cc-spot cc-spot--2" /><i class="cc-spot cc-spot--3" />
      <i v-for="star in STARS" :key="star.join()" class="cc-star" :style="{ left: `${star[0]}%`, top: `${star[1]}%` }" />
    </div>
    <svg class="cc-pads" aria-hidden="true">
      <defs>
        <linearGradient id="cc-ask-fill" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" class="cc-stop-a" /><stop offset="1" class="cc-stop-b" />
        </linearGradient>
      </defs>
      <!-- Each group's pad: pressed and dragged, it moves the whole group. -->
      <path
        v-for="pad in padList" :key="pad.key" :ref="el => keep(padEls, pad.key, el)"
        class="cc-pad" :class="[`cc-pad--${pad.kind}`, { 'is-leaving': pad.leaving }]" :data-pad="pad.key"
        @pointerdown="engine?.padDown(pad.key, $event)" @touchstart="holdTouch"
      />
      <!-- While one is held: lines to whom it has to do with. -->
      <g ref="lines" class="cc-lines" data-testid="colony-lines" />
    </svg>
    <div class="cc-cats">
      <div
        v-for="cat in catList" :key="cat.id" :ref="el => keep(catEls, cat.id, el)"
        class="cc-cat" :class="[`cc-cat--${cat.look}`, { 'is-held': heldId === cat.id, 'is-leaving': cat.leaving, 'is-passing': gateWho === cat.id, 'is-inside': insideId === cat.id }]"
        :data-cat="cat.id" :data-look="cat.look" :data-group="cat.land" role="button" :tabindex="cat.leaving ? -1 : 0"
        :aria-label="label(cat)" :aria-disabled="cat.leaving || undefined" :inert="gateWho === cat.id || undefined"
        @pointerdown="cat.leaving || engine?.catDown(cat.id, $event)" @pointerenter="hover(cat.id)" @pointerleave="hover(null)"
        @click="clicked(cat, $event)" @keydown="keyed(cat, $event)"
      >
        <span class="cc-cat__wander" data-wander>
          <span class="cc-cat__face" data-face>
            <FamiliarAvatar
              :avatar="cat.avatar" :profession="cat.profession" :look="cat.look" :leader="cat.leader" :size="BASE_PX" :shown-at="shownAt[cat.id]"
              :dragging="heldId === cat.id" :lean="heldId === cat.id ? lean : 0" :success-cue="cat.successCue" :success-enabled="successEnabled"
            />
          </span>
          <!-- What whoever shows the colony hangs on a familiar (the agency: the tag of its kind). It goes along, and is not turned with the face. -->
          <slot name="cat" :id="cat.id" />
        </span>
      </div>
      <!-- Dropped into it, a familiar puts its project away (once the user says so). Among the familiars: before those that stand there, behind the one in the hand. -->
      <div
        v-if="parting !== undefined" class="cc-gate" :class="{ on: gateShown, 'is-near': gateNear !== 'far', 'is-over': gateNear === 'in' }"
        :style="{ '--cc-door-size': `${doorSize}px`, ...(gateLift ? { '--cc-gate-lift': `${gateLift}px` } : {}) }" data-colony-gate data-testid="colony-gate" aria-hidden="true"
      >
        <span class="cc-gate__door"><ColonyGate v-if="gateWanted" :near="gateBusy ? 'in' : gateNear" :glow="gateBusy ? 1 : gateGlow" :giving="gateGiving" :gulps="gulps" /></span>
        <!-- Where a familiar's body has to be: apart from the picture, which grows and must not move the mark. -->
        <i ref="mouth" class="cc-gate__mouth" data-gate-mouth />
        <span class="cc-gate__word">{{ t('power.colony.gate') }}</span>
      </div>
    </div>
    <div class="cc-marks">
      <!-- A group's name and how it stands; a project's opens it in the familiar space. A team's list beside it. -->
      <div
        v-for="tag in tagList" :key="tag.key" :ref="el => keep(tagEls, tag.key, el)" class="cc-tag" :class="[`cc-tag--${tag.kind}`, { 'is-leaving': tag.leaving }]"
        :data-tag="tag.key" :inert="tag.leaving || undefined"
      >
        <component
          :is="tag.loose ? 'span' : 'button'" class="cc-tag__main" :type="tag.loose ? undefined : 'button'"
          :aria-label="tag.loose ? undefined : t('power.colony.openProject', { name: tag.name })" @click="tag.loose || emit('openLand', tag.key)"
        >
          <span class="cc-tag__name" :title="tag.name">{{ tag.name }}</span><span class="cc-tag__note">{{ tag.note }}</span>
        </component>
        <button
          v-for="team in tag.teams" :key="team.id" type="button" class="cc-tag__team" :class="{ 'is-open': openedTeam === team.id }"
          :data-team-list="team.id" :aria-label="t('power.colony.teamTasksOpen')" :aria-expanded="openedTeam === team.id"
          @click="emit('team', team.id, team.leader)"
        >{{ t('power.colony.team') }} · {{ t('power.colony.teamTasks') }}</button>
      </div>
      <!-- The others that wait for the user: a mark at the shoulder, pressed to show what it asks. -->
      <button
        v-for="mark in marks" :key="`mark:${mark.id}`" :ref="el => keepHang(mark.id, 'mark', el)" type="button" class="cc-mark" :class="{ 'is-inside': gateWho === mark.id }" :inert="gateWho === mark.id || undefined" data-hang="mark"
        :data-ask-label="mark.id" :aria-label="t('power.colony.askLabel', { name: mark.name })" :title="t('power.colony.markTip')"
        :style="{ '--cc-mark': `${mark.size}px` }" @pointerdown.stop @click.stop="markPressed(mark)"
      >?</button>
      <!-- What one said a moment ago, above its head. -->
      <span v-for="said in saids" :key="`said:${said.id}`" :ref="el => keepHang(said.id, 'said', el)" class="cc-said" :class="{ 'is-inside': gateWho === said.id }" data-hang="said" :data-said="said.id">{{ said.text }}</span>
      <div
        v-if="asker" ref="bubbleFrame" class="cc-ask" :class="{ 'is-inside': gateWho === asker.id }" :inert="gateWho === asker.id || undefined" :data-ask-of="asker.id" :data-side="bubbleSide" :style="{ '--cc-tail-y': `${tailY}px`, '--cc-tail-x': `${tailX}px` }"
      >
        <ColonyAsk
          :ask="asker.ask!" :name="asker.name" :project="askerProject" :busy="answering?.[asker.commission ?? ''] ?? ''" :error="failed?.[asker.commission ?? ''] ?? ''"
          :place="asker.commission" :side="bubbleSide" @answer="emit('answer', asker.id, $event)" @more="emit('ask', asker.id)"
        />
      </div>
      <div ref="tip" class="cc-tip" :class="{ 'is-on': !!tipCat }" role="tooltip" aria-hidden="true">
        <template v-if="tipCat">
          <span class="cc-tip__who">{{ tipCat.name }}</span>
          <span class="cc-tip__what">{{ tipWhat(tipCat) }}</span>
        </template>
      </div>
    </div>
    <!-- Back to the worked-out layout; only once the user moved a group. -->
    <el-button v-if="arranged" class="cc-tidy" size="small" data-testid="colony-tidy" @click="tidy">{{ t('power.colony.tidy') }}</el-button>
  </div>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, shallowReactive, watch } from 'vue'
import type { ComponentPublicInstance } from 'vue'
import { useI18n } from 'vue-i18n'
import type { GivenAnswer } from '../ask'
import FamiliarAvatar from './FamiliarAvatar.vue'
import ColonyAsk from './ColonyAsk.vue'
import { BASE_PX, arrange, clamp, placeBubble, rankOf, toPx, toWorld, workOut } from './canvas/arrange'
import type { ArrangeInput, Group, Memory, Pt } from './canvas/arrange'
import type { CatFacts, ColonyEngine, EngineHost, GateNear, Scene } from './canvas/engine'
import { catTransform, hangTransform, stillPads, tagTransform } from './canvas/paint'
import { fromPercent, movedPlace, placeKey, toPercent } from './canvas/persist'
import { useColonyPlaces } from './canvas/places'
import { bodyOf, kindOf, moodOf } from './members'
import type { ColonyMember, Territory } from './members'

const ColonyGate = defineAsyncComponent(() => import('./ColonyGate.vue'))

/**
 * The colony: all familiars on one ground, each project a group on a pad of its own. Where they
 * stand is worked out (`canvas/arrange.ts`) and drawn at once; the frame loop (`canvas/engine.ts`)
 * is loaded after the first screen and takes over from the same picture: the pads follow their
 * members and sway, the idle stroll and hop, and a drag moves them where it is let go.
 *
 * Where the user moved the groups is kept by the host (`canvas/places.ts`); "tidy" goes back to
 * the worked-out layout and forgets it. While what happened is replayed, nobody strolls and nobody
 * is picked up.
 */
const props = defineProps<{
  lands: Territory[]
  /** Whose question is shown in the bubble (one that waits, with a question and a commission). */
  askId: string | null
  answering?: Record<string, string>
  failed?: Record<string, string>
  replaying: boolean
  /** Whom each familiar has to do with besides the one that started it. */
  links?: Record<string, string[]>
  openedTeam?: string | null
  successEnabled?: boolean
  /** How a group stands, in the words of whoever shows it; the canvas's own where it has none. */
  noteFor?: (land: string) => string
  /**
   * The project whose putting away is being asked about or under way; empty: none. What went into the gate stays there
   * until this is empty again, and comes out if it is still there then. Not given: whoever shows the colony puts
   * nothing away, and there is no gate.
   */
  parting?: string
}>()
const emit = defineEmits<{
  /** A familiar was pressed (not dragged). */
  open: [land: string, id: string]
  /** A project's name was pressed. */
  openLand: [land: string]
  /** The whole of a question is asked for. */
  ask: [id: string]
  /** Another's question is to be shown in the bubble. */
  pickAsk: [id: string]
  answer: [id: string, given: GivenAnswer]
  team: [team: string, leader: string]
  holding: [held: boolean]
  /** A familiar went into the gate: its project is to be put away (told back by `parting`). */
  part: [land: string]
  /** The gate opened for somebody to go through it, or closed behind the last: until then the canvas is still needed. */
  gate: [open: boolean]
}>()
const { t, te } = useI18n()

const STARS = [[8, 14], [23, 72], [47, 9], [71, 22], [88, 64], [94, 11], [61, 86]] as const
const MIN_H = 460
/** A bubble wider than this share of the canvas is not given room in the layout. */
const BUBBLE_SHARE = 0.4

// ── What is shown ───────────────────────────────────────────────
interface CatView extends ColonyMember { land: string; leaving?: boolean }
const memberLand = computed(() => {
  const by = new Map<string, Territory>()
  for (const land of props.lands) for (const m of land.members) if (!m.hidden) by.set(m.id, land)
  return by
})
const present = computed<CatView[]>(() => props.lands.flatMap(land => land.members.filter(m => !m.hidden).map(m => ({ ...m, land: land.key }))))
// Those that left, while they walk off (only with the frame loop there and motion allowed).
const leavingCats = shallowReactive(new Map<string, CatView>())
const catList = computed(() => [...present.value, ...leavingCats.values()])
const byId = computed(() => new Map(present.value.map(cat => [cat.id, cat])))

const counted = (land: Territory) => land.members.filter(m => !m.hidden)
function noteOf(land: Territory) {
  const list = counted(land)
  const rank = rankOf(list.map(bodyOf))
  if (rank === 0) return { kind: 'ask', note: t('power.colony.tags.waiting') }
  if (rank === 1) return { kind: 'busy', note: t('power.colony.tags.busy', { count: list.filter(m => moodOf(m.look) === 'busy').length }) }
  if (rank === 2) return { kind: 'idle', note: t('power.colony.tags.idle') }
  return { kind: 'rest', note: t('power.colony.tags.rest') }
}
const groupsNow = computed(() => props.lands.filter(land => counted(land).length).map(land => {
  const { kind, note: usual } = noteOf(land)
  const note = props.noteFor?.(land.key) || usual
  // A team of two or more with its leader there: its list is opened from beside the name.
  const teams = new Map<string, { id: string; leader: string | null; size: number }>()
  for (const m of counted(land)) {
    if (!m.team) continue
    const team = teams.get(m.team) ?? { id: m.team, leader: null, size: 0 }
    team.size += 1
    if (m.leader) team.leader = m.id
    teams.set(m.team, team)
  }
  return {
    key: land.key, name: land.name, loose: land.loose, kind, note, leaving: false,
    teams: [...teams.values()].filter((team): team is { id: string; leader: string; size: number } => !!team.leader && team.size > 1),
  }
}))
type TagView = (typeof groupsNow.value)[number]
const leavingGroups = shallowReactive(new Map<string, TagView>())
const tagList = computed(() => [...groupsNow.value, ...leavingGroups.values()])
const padList = computed(() => tagList.value.map(tag => ({ key: tag.key, kind: tag.kind, leaving: tag.leaving })))

const asker = computed(() => {
  const cat = props.askId ? byId.value.get(props.askId) : undefined
  return cat && cat.look === 'waiting_user' && cat.ask && cat.commission ? cat : null
})
const askerProject = computed(() => {
  const land = asker.value ? memberLand.value.get(asker.value.id) : undefined
  return land && !land.loose ? land.name : null
})
// Every other one that waits for the user has a mark: one with a question to show puts it in the bubble; one not
// there yet is answered in full; one that waits with no question (for a word in its talk) is opened there.
type MarkKind = 'bubble' | 'unborn' | 'talk'
const marks = computed(() => present.value
  .filter(cat => cat.id !== asker.value?.id && ((cat.look === 'waiting_user' && cat.commission) || cat.look === 'unborn'))
  .map(cat => ({
    id: cat.id, name: cat.name, land: cat.land, size: markSize.value,
    kind: (cat.look === 'unborn' ? 'unborn' : cat.ask ? 'bubble' : 'talk') as MarkKind,
  })))
function markPressed(mark: { id: string; land: string; kind: MarkKind }) {
  if (mark.kind === 'bubble') emit('pickAsk', mark.id)
  else if (mark.kind === 'unborn') emit('ask', mark.id)
  else emit('open', mark.land, mark.id)
}
const saids = computed(() => present.value.filter(cat => cat.said && cat.id !== asker.value?.id).map(cat => ({ id: cat.id, text: cat.said })))
const markSize = ref(28)
// The gate is a little larger than a familiar as they are drawn now, and never so small that one is hard to aim at it.
const doorSize = ref(176)
// How large each familiar is shown (whole pixels): its marks are sized for that, though it is laid out at BASE_PX.
const shownAt = shallowReactive<Record<string, number>>({})

// ── The layout ──────────────────────────────────────────────────
const world = ref<HTMLElement | null>(null)
const lines = ref<SVGGElement | null>(null)
const tip = ref<HTMLElement | null>(null)
const bubbleFrame = ref<HTMLElement | null>(null)
/** How large the bubble was when its room was last made (`relayout`). */
let bubbleSize = ''
const catEls = new Map<string, HTMLElement>()
const padEls = new Map<string, SVGPathElement>()
const tagEls = new Map<string, HTMLElement>()
const hangEls = new Map<string, Map<string, HTMLElement>>()
const NONE: HTMLElement[] = []
function keep<E extends Element>(into: Map<string, E>, key: string, el: Element | ComponentPublicInstance | null) {
  if (el instanceof Element) into.set(key, el as E)
  else into.delete(key)
}
function keepHang(id: string, kind: string, el: Element | ComponentPublicInstance | null) {
  const mine = hangEls.get(id) ?? new Map<string, HTMLElement>()
  if (el instanceof HTMLElement) mine.set(kind, el)
  else mine.delete(kind)
  if (mine.size) hangEls.set(id, mine)
  else hangEls.delete(id)
}

/** A touch that starts on a pad drags it, never scrolls the page (the pointer events go on as they do). */
function holdTouch(e: TouchEvent) {
  // Only where the pad can be dragged now (not while groups may not be moved yet): otherwise the page scrolls.
  if (e.cancelable && engine?.canEdit() && !props.replaying) e.preventDefault()
}

const ready = ref(false)
// The height the window gives the canvas, and the height it is drawn at: higher where the colony
// would otherwise be drawn smaller than MIN_PX (a narrow window), the page then scrolling.
let roomHeight = MIN_H
const height = ref(MIN_H)
const memory: Memory = colonyMemory
const arranged = ref(!!memory.manual)
let scene: Scene | null = null
type BubbleSide = 'left' | 'right' | 'below' | 'above'
const SIDES: Record<number, BubbleSide> = { 1: 'right', [-1]: 'left', 2: 'below', [-2]: 'above' }
const bubbleSide = ref<BubbleSide>('right')
// Where the tail meets the bubble's edge: down its side beside the familiar, across its top or bottom under or above the group.
const tailY = ref(40)
const tailX = ref(40)
const { places, loaded: placesLoaded, tried: placesTried, load: loadPlaces, put: putPlaces, flush: flushPlaces, forgetAll: forgetPlaces } = useColonyPlaces()

/** The canvas's height: the window's, below where it starts, never less than MIN_H. */
function fitHeight() {
  const el = world.value
  if (!el) return
  let scroller: HTMLElement | null = el.parentElement
  while (scroller && !/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)) scroller = scroller.parentElement
  const box = el.getBoundingClientRect()
  const top = scroller ? box.top - scroller.getBoundingClientRect().top + scroller.scrollTop : box.top + window.scrollY
  const room = scroller ? scroller.clientHeight : window.innerHeight
  roomHeight = Math.max(MIN_H, Math.round(room - top - 64))
  height.value = roomHeight
}

function groupsFor(): Group[] {
  return groupsNow.value.map(g => {
    const land = props.lands.find(each => each.key === g.key)!
    const tagEl = tagEls.get(g.key)
    // Measured where it is drawn; guessed from its words until then.
    const tag = tagEl?.offsetWidth ? { w: tagEl.offsetWidth, h: tagEl.offsetHeight } : { w: (g.name.length + g.note.length + 1.5) * 13.5 + 34, h: 26 }
    return { key: g.key, loose: g.loose, bodies: counted(land).map(bodyOf), tag }
  })
}

function factsFor(): Map<string, CatFacts> {
  const facts = new Map<string, CatFacts>()
  for (const land of props.lands) {
    const list = counted(land)
    for (const m of list) {
      const related = new Set(props.links?.[m.id] ?? [])
      if (m.parent) related.add(m.parent)
      for (const other of list) if (other.parent === m.id) related.add(other.id)
      related.delete(m.id)
      facts.set(m.id, {
        kind: kindOf(m, land, list.length), mood: moodOf(m.look),
        still: m.look === 'unborn' || props.replaying, partable: !land.loose && !props.replaying && props.parting !== undefined, related: [...related],
      })
    }
  }
  return facts
}

/** Where the user put the groups before, from the host: taken once the colony is laid out the worked-out way first. */
/**
 * Where the user put the groups before, from the host. Before anything was moved here: taken at once. Read late
 * (after the user moved a group here): returned, to be put on the canvas as it is finally drawn (`relayout`).
 */
function adoptPlaces(groups: Group[], W: number, ask: ArrangeInput['ask']): Array<[string, Pt]> {
  const late: Array<[string, Pt]> = []
  if (!placesLoaded.value) return late
  // A group in the user's hand when the host is read keeps where it is (a drag adds to that); it takes the host's
  // place once let go, unless the user moved it (`keepPlaces`).
  const inHand = engine?.inHand() ?? new Set<string>()
  if (memory.manual) {
    // Read only after the user moved a group here: the others stand where the host kept them
    // (the scale and the height stay as they are now). And those held back while in hand.
    if (!movedEarly.size && !adoptLater.size) return late
    const wanted = new Set([...(movedEarly.size ? groups.map(g => g.key).filter(key => !movedEarly.has(key)) : []), ...adoptLater])
    for (const key of wanted) {
      if (inHand.has(key)) { adoptLater.add(key); continue }
      adoptLater.delete(key)
      // Just put down by the user (laid out before it is sent): where it is now is theirs.
      if (key === memory.hot) continue
      const at = places.value[placeKey(key)]
      if (at) late.push([key, at])
    }
    movedEarly.clear()
    return late
  }
  const saved = groups.map(g => [g, places.value[placeKey(g.key)]] as const).filter(([, at]) => !!at)
  if (!saved.length) return late
  const L0 = workOut({ groups, W, room: roomHeight, ask, pinned: inHand }, memory)
  memory.manual = { s: L0.s, mx: L0.mx, my: L0.my, h: L0.H }
  for (const [group, at] of saved) {
    if (inHand.has(group.key)) { adoptLater.add(group.key); continue }
    const c = L0.clusters.find(each => each.key === group.key)
    if (!c || !at) continue
    const w = toWorld(L0, fromPercent(at, W, L0.H))
    memory.pos[group.key] = { x: w.x - c.cen.x, y: w.y - c.cen.y }
  }
  return late
}

function relayout() {
  const el = world.value
  if (!el) return
  const W = el.clientWidth
  if (!W) return
  // A bubble no wider than the canvas leaves room for.
  el.style.setProperty('--cc-room', `${Math.max(160, W - 16)}px`)
  const groups = groupsFor()
  const frame = bubbleFrame.value
  const bubbleW = frame?.offsetWidth || 280
  bubbleSize = frame ? `${frame.offsetWidth}x${frame.offsetHeight}` : ''
  // Room is kept for the bubble beside its familiar; where that would take most of the canvas's width, under its group.
  const ask = asker.value && frame
    ? { id: asker.value.id, w: bubbleW, h: frame.offsetHeight || 150, place: bubbleW <= W * BUBBLE_SHARE ? 'side' as const : 'below' as const }
    : null
  const late = adoptPlaces(groups, W, ask)
  // Once the user moved a group, the scale, the middle and the canvas's height stay.
  const manualH = () => Math.max(roomHeight, memory.manual?.h ?? roomHeight)
  // Groups in the user's hand stay where they are while the others make room (a drag adds to where it began).
  const pinned = engine?.inHand()
  let L = memory.manual ? arrange({ groups, W, H: manualH(), ask, pinned }, memory) : workOut({ groups, W, room: roomHeight, ask, pinned }, memory)
  // Places read late: where the host keeps them on the canvas as it is drawn now (its scale and height), laid out
  // again (twice, as giving way may move them). The scale stays: worked out anew, it would move the groups the user
  // put somewhere on the canvas (and have them sent again); one that does not fit at it is kept inside by the edges.
  for (let pass = 0; pass < 2 && late.length && memory.manual; pass += 1) {
    for (const [key, at] of late) {
      const c = L.clusters.find(each => each.key === key)
      if (!c) continue
      const w = toWorld(L, fromPercent(at, L.W, L.H))
      memory.pos[key] = { x: w.x - c.cen.x, y: w.y - c.cen.y }
    }
    L = arrange({ groups, W, H: manualH(), ask, pinned }, memory)
  }
  const H = L.H
  height.value = H
  arranged.value = !!memory.manual
  markSize.value = Math.max(26, Math.round(L.s * 0.3))
  doorSize.value = Math.round(clamp(L.s * 1.35, 124, 176))
  for (const c of L.cats) {
    const px = Math.round(c.size)
    if (shownAt[c.id] !== px) shownAt[c.id] = px
  }
  const tags = new Map(groups.map(g => [g.key, g.tag] as const))
  let bubble: Scene['bubble'] = null
  if (ask && frame) {
    const spot = placeBubble(L, { w: ask.w, h: ask.h }, tags)
    const cat = L.cats.find(c => c.id === ask.id)
    if (spot && cat) {
      bubble = { id: ask.id, x: spot.x, y: spot.y }
      bubbleSide.value = SIDES[spot.side] ?? 'right'
      tailY.value = Math.round(clamp(cat.y - cat.size * 0.2 - spot.y, 22, Math.max(22, ask.h - 22)))
      tailX.value = Math.round(clamp(cat.x - spot.x, 22, Math.max(22, ask.w - 22)))
    }
  }
  scene = { layout: L, facts: factsFor(), bubble, tags }
  el.querySelector('svg.cc-pads')?.setAttribute('viewBox', `0 0 ${W} ${H}`)
  if (engine) engine.setScene(scene)
  else paintStill(scene)
  ready.value = true
}

/** The layout standing still: what shows before the frame loop is there. */
function paintStill(s: Scene) {
  const L = s.layout
  for (const c of L.cats) {
    const el = catEls.get(c.id)
    if (el) { el.style.transform = catTransform(c.x, c.y, c.size); el.style.zIndex = String(Math.round(c.y)) }
    for (const hang of hangEls.get(c.id)?.values() ?? []) hang.style.transform = hangTransform(hang.dataset.hang, { x: c.x, y: c.y, size: c.size, lift: 0 })
  }
  const pads = stillPads(L)
  for (const g of L.groups) {
    padEls.get(g.key)?.setAttribute('d', pads.get(g.key) ?? '')
    const tag = tagEls.get(g.key)
    if (tag) tag.style.transform = tagTransform(g.tagAt.x, g.tagAt.y, s.tags.get(g.key)?.w ?? 0, L.W)
  }
  if (s.bubble && bubbleFrame.value) bubbleFrame.value.style.transform = `translate(${Math.round(s.bubble.x * 10) / 10}px, ${Math.round(s.bubble.y * 10) / 10}px)`
}

// ── The frame loop, after the first screen ──────────────────────
let engine: ColonyEngine | null = null
let unmounted = false
const heldId = ref<string | null>(null)
const lean = ref(0)
const mouth = ref<HTMLElement | null>(null)
const gateNear = ref<GateNear>('far')
const gateGlow = ref(0)
// Somebody goes into the gate, is in it, or comes out of it.
const gateBusy = ref(false)
/** The one on its way in or out, or inside: what hangs on it is not shown meanwhile. Inside, it is not shown either. */
const gateWho = ref<string | null>(null)
const insideId = ref<string | null>(null)
/** One was inside and is on its way out again. */
const gateGiving = ref(false)
const gulps = ref(0)
const gateShown = computed(() => gateBusy.value || (!!heldId.value && !!scene?.facts.get(heldId.value)?.partable))
// How it is drawn is read once a familiar is pointed at: no part of the first screen.
const gateWanted = ref(false)
// The gate stands at the foot of the part of the canvas in view: the canvas may run on below the window's edge,
// and a familiar carried by a finger cannot scroll there (the page's scrolling, by the wheel, moves it along).
const gateLift = ref(0)
function placeGate() {
  const el = world.value
  const gate = el?.querySelector<HTMLElement>('[data-colony-gate]')
  if (!el || !gate) return
  const box = el.getBoundingClientRect()
  let shownTo = window.innerHeight
  for (let up = el.parentElement; up; up = up.parentElement) {
    if (getComputedStyle(up).overflowY !== 'visible') shownTo = Math.min(shownTo, up.getBoundingClientRect().bottom)
  }
  const edge = parseFloat(getComputedStyle(el).getPropertyValue('--nk-s-3')) || 12
  gateLift.value = Math.round(clamp(box.bottom - shownTo, 0, Math.max(0, box.height - gate.offsetHeight - 2 * edge)))
  // Written at once: where its mouth is may be asked in this very moment.
  gate.style.setProperty('--cc-gate-lift', `${gateLift.value}px`)
}
function followGate(on: boolean) {
  if (on) {
    window.addEventListener('scroll', placeGate, true)
    window.addEventListener('resize', placeGate)
  } else {
    window.removeEventListener('scroll', placeGate, true)
    window.removeEventListener('resize', placeGate)
  }
}
watch(gateShown, (on) => {
  followGate(on)
  if (on) placeGate()
})
// The canvas grew or shrank while one is held (others came or went): once it stands at its new height.
watch(height, () => { if (gateShown.value) placeGate() }, { flush: 'post' })
const host: EngineHost = {
  get world() { return world.value! },
  memory,
  catEl: id => catEls.get(id) ?? null,
  padEl: key => padEls.get(key) ?? null,
  tagEl: key => tagEls.get(key) ?? null,
  hangers: id => { const mine = hangEls.get(id); return mine ? [...mine.values()] : NONE },
  bubbleEl: () => bubbleFrame.value,
  tipEl: () => tip.value,
  linesEl: () => lines.value,
  gateMouth() {
    // Not shown yet (the first move of a drag asks before it is): put where it is about to open, not where it last stood.
    if (!gateShown.value) placeGate()
    const box = mouth.value?.getBoundingClientRect()
    if (!box?.width || !world.value) return null
    const at = world.value.getBoundingClientRect()
    return { x: box.left - at.left + box.width / 2, y: box.top - at.top + box.height / 2, rx: box.width / 2, ry: box.height / 2 }
  },
  relayout,
  held(id, by) {
    const was = heldId.value
    heldId.value = id
    lean.value = by
    if (!!was !== !!id) emit('holding', !!id)
  },
  gateAt(how, glow) {
    gateNear.value = how
    gateGlow.value = glow
  },
  gateTook(id, inside) {
    gateGiving.value = !!id && !inside && insideId.value === id
    gateWho.value = id
    insideId.value = inside ? id : null
  },
  gateGulp() { gulps.value += 1 },
  gateBusy(on) {
    gateBusy.value = on
    emit('gate', on)
  },
  parted(id) {
    const land = memberLand.value.get(id)
    if (land && !land.loose) emit('part', land.name)
    else engine?.giveBack()
  },
  moved: key => keepPlaces(key),
  // A drag ended: a group held back while in hand takes the host's place now, unless it was moved. And what waited for
  // the one in hand: all laid out anew, or parted from another in hand (a moment later: a drag may end amid a new layout).
  released: () => {
    if (adoptLater.size) relayout()
    else void nextTick(() => { if (!unmounted) relayout() })
  },
  gone(id) { leavingCats.delete(id) },
}

function loadEngine() {
  if (engine || unmounted) return
  void import('./canvas/engine').then(({ ColonyEngine }) => {
    if (unmounted || engine) return
    engine = new ColonyEngine(host)
    engine.setFrozen(props.replaying)
    // Not moved before where they were left is known (or could not be read): nothing to undo once it is.
    engine.setEditable(placesTried.value)
    // Measured and probed through the canvas element (tests, the PR's timings).
    Object.defineProperty(world.value!, '__colony', { value: engine, configurable: true })
    if (scene) engine.setScene(scene)
  }).catch(() => {
    // Without it the colony stands still: everything is there, nothing moves.
  })
}

// ── Where the user put them ─────────────────────────────────────
function keepPlaces(movedKey: string) {
  const L = scene?.layout
  if (!L) return
  arranged.value = true
  // Moved by the user: where it is now is theirs, not what the host kept when it was in hand.
  adoptLater.delete(movedKey)
  const changes: Record<string, { x: number; y: number }> = {}
  for (const c of L.clusters) {
    // Before the host was read, only the group the user moved: the others' places there are not known yet,
    // and where they stand here (worked out) would overwrite them.
    if (!placesLoaded.value && c.key !== movedKey) continue
    if (!placesLoaded.value) movedEarly.add(movedKey)
    // Held back while in hand: the host's place is still to be taken for it (or the user's, once moved).
    if (adoptLater.has(c.key)) continue
    const at = toPercent(toPx(L, { x: c.o.x + c.cen.x, y: c.o.y + c.cen.y }), L.W, L.H)
    const key = placeKey(c.key)
    if (movedPlace(places.value[key], at)) changes[key] = at
  }
  putPlaces(changes)
}
function tidy() {
  // What was let go a moment ago gathers no more: it walks to its place in the worked-out layout.
  engine?.forgetMoves()
  // Every group's place the host keeps (once it was read, also of groups not shown now).
  forgetPlaces(groupsNow.value.map(g => placeKey(g.key)))
  resetColonyMemory()
  arranged.value = false
  relayout()
}

// ── Pressing and pointing ───────────────────────────────────────
function clicked(cat: CatView, event: MouseEvent) {
  if (cat.leaving) return
  // The click that ends a drag opens nothing.
  if (engine?.justDragged()) { event.preventDefault(); return }
  emit('open', cat.land, cat.id)
}
const ARROWS: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }
function keyed(cat: CatView, event: KeyboardEvent) {
  if (cat.leaving) return
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    emit('open', cat.land, cat.id)
    return
  }
  const step = ARROWS[event.key]
  // Until the frame loop is there and the groups may be moved (or where it could not be loaded) the keys do what they always do.
  if (!step || !engine?.canEdit()) return
  event.preventDefault()
  engine.nudge(cat.id, step[0], step[1])
}
const tipId = ref<string | null>(null)
const tipCat = computed(() => (tipId.value ? byId.value.get(tipId.value) ?? null : null))
function hover(id: string | null) {
  if (id) gateWanted.value = true
  tipId.value = id && !heldId.value ? id : null
  if (engine) engine.setTip(tipId.value)
  else if (tipId.value && tip.value && scene) {
    const c = scene.layout.cats.find(each => each.id === tipId.value)
    if (c) tip.value.style.transform = `translate(${Math.round(c.x * 10) / 10}px, ${Math.round((c.y + c.size * 0.42) * 10) / 10}px) translate(-50%, 0)`
  }
}
function stateWord(look: string) {
  const key = `power.home.states.${look}`
  return te(key) ? t(key) : look
}
function tipWhat(cat: CatView) {
  if (cat.look === 'unborn') return t('power.colony.besideTip')
  return cat.doing ? `${stateWord(cat.look)} · ${cat.doing}` : stateWord(cat.look)
}
function label(cat: CatView) {
  return cat.look === 'unborn'
    ? t('power.colony.unbornLabel', { name: cat.name })
    : t('power.colony.catLabel', { name: cat.name, state: stateWord(cat.look) })
}

// ── Keeping up ──────────────────────────────────────────────────
/** What the layout depends on: who is in which group, how they stand, the names, the open question, whom each has to do with. */
const askFailed = computed(() => (asker.value ? props.failed?.[asker.value.commission ?? ''] ?? '' : ''))
const signature = computed(() => [
  props.askId ?? '', askFailed.value, JSON.stringify(props.links ?? {}),
  ...groupsNow.value.map(g => `${g.key}|${g.name}|${g.note}|${g.teams.map(team => team.id).join(',')}|${
    counted(props.lands.find(land => land.key === g.key)!).map(m => `${m.id}:${moodOf(m.look)}:${m.leader ? 1 : 0}:${m.parent ?? ''}`).join(',')}`),
].join(';'))

function motionAllowed() {
  return !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}
watch(present, (now, before) => {
  // Those that left walk off where the loop is there to walk them; otherwise they go at once.
  if (!engine || !motionAllowed() || !before) return
  const still = new Set(now.map(cat => cat.id))
  for (const cat of before) {
    if (still.has(cat.id) || leavingCats.has(cat.id)) continue
    const going = { ...cat, leaving: true }
    leavingCats.set(cat.id, going)
    // Itself only: it may have come back and left again meanwhile.
    setTimeout(() => { if (leavingCats.get(cat.id) === going) leavingCats.delete(cat.id) }, 4000)
  }
  for (const id of [...leavingCats.keys()]) if (still.has(id)) leavingCats.delete(id)
})
watch(groupsNow, (now, before) => {
  if (!before || !motionAllowed() || !engine) return
  const still = new Set(now.map(g => g.key))
  for (const g of before) {
    if (still.has(g.key) || leavingGroups.has(g.key)) continue
    const going = { ...g, leaving: true }
    leavingGroups.set(g.key, going)
    setTimeout(() => { if (leavingGroups.get(g.key) === going) leavingGroups.delete(g.key) }, 1600)
  }
  for (const key of [...leavingGroups.keys()]) if (still.has(key)) leavingGroups.delete(key)
})
watch(signature, () => relayout(), { flush: 'post' })
// The bubble grew or shrank (another question of the same familiar, an error said in it): its room is made anew.
watch(bubbleFrame, (el, _, onCleanup) => {
  if (!el || typeof ResizeObserver === 'undefined') return
  const watcher = new ResizeObserver(() => {
    if (unmounted || `${el.offsetWidth}x${el.offsetHeight}` === bubbleSize) return
    relayout()
  })
  watcher.observe(el)
  onCleanup(() => watcher.disconnect())
}, { flush: 'post' })
// What hangs on a familiar (a mark, what it said) came or changed with nothing else changing: put where it belongs
// at once, also while the loop stands still (reduced motion, nothing moving) or is not there yet.
const hanging = computed(() => [...marks.value.map(mark => mark.id), '|', ...saids.value.map(said => `${said.id}:${said.text}`)].join(','))
watch(hanging, () => {
  if (engine) engine.kick()
  else if (scene) paintStill(scene)
}, { flush: 'post' })
// Not put away after all, or put away and gone: whoever is still there comes out of the gate.
watch(() => props.parting, now => { if (!now) engine?.giveBack() })
watch(() => props.replaying, frozen => { engine?.setFrozen(frozen); if (scene) relayout() })
watch(placesLoaded, loaded => { if (loaded && (!memory.manual || movedEarly.size)) relayout() })
watch(placesTried, on => engine?.setEditable(on))
// A held one that went (its project put away elsewhere) is let go: nothing is said of the gate any more.
watch(present, now => { if (heldId.value && !now.some(cat => cat.id === heldId.value)) host.held(null, 0) })

let sizeWatch: ResizeObserver | null = null
let lastWidth = 0
const ENGINE_AFTER_MS = 400
let engineTimer: ReturnType<typeof setTimeout> | null = null
let retry: ReturnType<typeof setInterval> | null = null
function onResize() {
  fitHeight()
  relayout()
}
function onOnline() {
  void loadPlaces()
  void flushPlaces()
}
onMounted(() => {
  fitHeight()
  relayout()
  if (typeof ResizeObserver !== 'undefined' && world.value) {
    sizeWatch = new ResizeObserver(() => {
      const w = world.value?.clientWidth ?? 0
      if (w && Math.abs(w - lastWidth) > 0.5) { lastWidth = w; onResize() }
    })
    sizeWatch.observe(world.value)
    lastWidth = world.value.clientWidth
  }
  window.addEventListener('resize', onResize)
  window.addEventListener('online', onOnline)
  void loadPlaces()
  // Read again while the first read failed; send again what was not taken.
  retry = setInterval(() => { void loadPlaces(); void flushPlaces() }, 5000)
  // After the first screen: a moment after it is drawn, once the page is idle. The colony stands
  // still until then, drawn the same.
  engineTimer = setTimeout(() => {
    if (typeof requestIdleCallback === 'function') requestIdleCallback(loadEngine, { timeout: 1000 })
    else loadEngine()
  }, ENGINE_AFTER_MS)
})
onBeforeUnmount(() => {
  unmounted = true
  if (engineTimer) clearTimeout(engineTimer)
  sizeWatch?.disconnect()
  window.removeEventListener('resize', onResize)
  window.removeEventListener('online', onOnline)
  followGate(false)
  if (retry) clearInterval(retry)
  engine?.destroy()
  engine = null
  void flushPlaces()
  if (heldId.value) emit('holding', false)
})
defineExpose({ relayout, tidy })
</script>

<script lang="ts">
import { newMemory as freshMemory } from './canvas/arrange'

/** Where the groups stand, kept while the page is open: coming back to the home page goes on from there. */
const colonyMemory = freshMemory()
/** Groups the user moved before the host was read: where they stand is the user's, not what the host kept. */
const movedEarly = new Set<string>()
/** Groups in the user's hand when the host was read: they take the host's place once let go (unless moved). */
const adoptLater = new Set<string>()
/** Forget every move (tidying up; tests). */
export function resetColonyMemory() {
  Object.assign(colonyMemory, freshMemory())
  movedEarly.clear()
  adoptLater.clear()
}
</script>

<style>
/* Not scoped: every class here starts with `cc-` (the canvas's own), which keeps the first screen's styles smaller. */
/* Clipped, never scrolled: focus moving to something near its edge must not shift what is drawn away from where the loop puts it. */
.cc {
  position: relative; overflow: clip; isolation: isolate; box-sizing: border-box; min-height: 460px;
  border-radius: var(--nk-r-panel); background: color-mix(in srgb, var(--nk-sky-a) 30%, transparent);
  user-select: none; -webkit-user-select: none;
}
/* Nothing is shown before the first layout is written (one frame at most). */
.cc:not(.is-ready) > :is(.cc-pads, .cc-cats, .cc-marks) { visibility: hidden; }

.cc-env { position: absolute; inset: 0; z-index: 0; pointer-events: none; }
.cc-beam {
  position: absolute; top: -30%; left: 6%; width: 34%; height: 160%; transform: rotate(24deg); transform-origin: 50% 0;
  background: linear-gradient(90deg, transparent, color-mix(in srgb, var(--nk-star) 78%, transparent) 46%, color-mix(in srgb, var(--nk-star) 40%, transparent) 62%, transparent);
  opacity: calc(var(--nk-sheen-a) * .95);
}
.cc-spot { position: absolute; border-radius: 50%; background: radial-gradient(closest-side, color-mix(in srgb, var(--nk-star) 85%, transparent), transparent); opacity: calc(var(--nk-sheen-a) * 1.1); }
.cc-spot--1 { left: 38%; top: 66%; width: 22%; height: 18%; }
.cc-spot--2 { left: 54%; top: 80%; width: 12%; height: 10%; }
.cc-spot--3 { left: 30%; top: 84%; width: 8%; height: 7%; }
.cc-star {
  position: absolute; width: 9px; height: 9px; background: var(--nk-star);
  clip-path: polygon(50% 0, 61% 39%, 100% 50%, 61% 61%, 50% 100%, 39% 61%, 0 50%, 39% 39%);
  opacity: calc(var(--nk-flare-gain) * .85);
}
.cc-star:nth-child(2n) { width: 6px; height: 6px; opacity: calc(var(--nk-flare-gain) * .6); }

.cc-pads { position: absolute; inset: 0; z-index: 1; width: 100%; height: 100%; overflow: visible; }
.cc-pad {
  stroke-width: var(--nk-stroke); cursor: grab;
  /* The shape (d) is written every frame; only colour and the fading of one that goes are eased here. */
  transition: fill var(--nk-t-slow) var(--nk-ease), stroke var(--nk-t-slow) var(--nk-ease), opacity calc(var(--nk-t-slow) * 2.5) var(--nk-ease);
}
.cc-pad--ask { fill: url(#cc-ask-fill); stroke: color-mix(in srgb, var(--nk-lit-b) 70%, transparent); filter: drop-shadow(var(--nk-lit-glow)); }
.cc-stop-a { stop-color: var(--nk-pink); stop-opacity: .2; }
.cc-stop-b { stop-color: var(--nk-lit-b); stop-opacity: .42; }
.cc-pad--busy { fill: color-mix(in srgb, var(--nk-icon) 17%, transparent); stroke: color-mix(in srgb, var(--nk-primary) 42%, transparent); }
.cc-pad--idle { fill: color-mix(in srgb, var(--nk-line) 22%, transparent); stroke: color-mix(in srgb, var(--nk-primary) 20%, transparent); }
.cc-pad--rest { fill: color-mix(in srgb, var(--nk-line) 13%, transparent); stroke: color-mix(in srgb, var(--nk-line) 34%, transparent); }
.cc-pad:hover { stroke-width: calc(var(--nk-stroke) * 1.6); }
.cc-pad.is-leaving { opacity: 0; pointer-events: none; }
.cc.is-replaying .cc-pad { cursor: default; }
.cc.is-moving-pad, .cc.is-moving-pad .cc-pad { cursor: grabbing; }
.cc-lines line { stroke: var(--nk-primary); stroke-width: 2; stroke-dasharray: 5 5; }

.cc-cats, .cc-marks { position: absolute; inset: 0; pointer-events: none; }
.cc-cats { z-index: 2; }
.cc-marks { z-index: 3; }
/* While one is held (and the gate shows): above the names and marks, so neither the one held nor the gate is hidden behind them. */
.cc.is-holding .cc-cats { z-index: 5; }
.cc-cat {
  position: absolute; left: 0; top: 0; width: 160px; height: 160px; transform-origin: 0 0; outline: none; pointer-events: none;
  transition: opacity var(--nk-t-slow) var(--nk-ease);
}
/* What is pressed and dragged is the familiar's body, not its whole square. */
.cc-cat::before { content: ""; position: absolute; left: 16%; top: 38%; width: 68%; height: 52%; border-radius: 50%; pointer-events: auto; cursor: grab; }
/* Only what is dragged keeps touches for itself; the ground between scrolls the page (a narrow window's canvas grows higher).
   A pad is an SVG shape, which touch-action does not reach: a touch that starts on one is kept by `holdTouch`. */
.cc-cat { touch-action: none; }
.cc-cat--unborn::before { cursor: pointer; }
.cc.is-replaying .cc-cat::before { cursor: pointer; }
.cc-cat:focus-visible::before { box-shadow: 0 0 0 calc(var(--nk-stroke) * 2) var(--nk-primary); }
.cc-cat.is-held::before { cursor: grabbing; }
.cc-cat.is-leaving { opacity: 0; transition: opacity calc(var(--nk-t-slow) * 2.5) var(--nk-ease); }
.cc-cat.is-leaving::before { pointer-events: none; }
/* In the gate, what is left of it is a dot: not seen, and nothing of it hangs about. */
.cc-cat.is-inside, .cc-mark.is-inside, .cc-said.is-inside, .cc-ask.is-inside { opacity: 0; pointer-events: none; }
.cc-cat.is-passing { transition: none; }
.cc-cat__wander, .cc-cat__face { position: absolute; inset: 0; display: block; }
/* Hops squash and stretch from the feet (in the 160 px square, at 80, 139). */
.cc-cat__wander { transform-origin: 80px 139px; }
.cc-cat__face { transition: transform var(--nk-t-slow) var(--nk-ease); }
.cc-cat__face.is-left { transform: scaleX(-1); }
.cc-cat.is-walking .cc-cat__face > * { animation: cc-step max(var(--nk-t-base), 300ms) ease-in-out infinite alternate; }
@keyframes cc-step { from { translate: 0 0; } to { translate: 0 -5px; } }

.cc-tag {
  position: absolute; left: 0; top: 0; display: inline-flex; align-items: center; gap: 2px; pointer-events: auto; white-space: nowrap;
  max-width: calc(var(--cc-room, 100%) - 8px);
  transition: opacity var(--nk-t-slow) var(--nk-ease);
}
.cc-tag.is-leaving { opacity: 0; pointer-events: none; }
.cc-tag__main {
  display: inline-flex; align-items: baseline; min-width: 0; gap: var(--nk-s-2); padding: var(--nk-s-1) var(--nk-s-3); border: 0; border-radius: var(--nk-r-row);
  background: color-mix(in srgb, var(--nk-surface-solid) 70%, transparent); color: var(--nk-ink); font: inherit;
  transition: background var(--nk-t-fast) var(--nk-ease);
}
button.cc-tag__main { cursor: pointer; }
button.cc-tag__main:hover { background: var(--nk-surface-solid); }
button.cc-tag__main:focus-visible, .cc-tag__team:focus-visible, .cc-mark:focus-visible { outline: calc(var(--nk-stroke) * 1.4) solid var(--nk-primary); outline-offset: 2px; }
.cc-tag__name { min-width: 0; overflow: hidden; text-overflow: ellipsis; font: var(--nk-type-label); font-weight: 500; letter-spacing: calc(var(--nk-ls, 1) * .08em); }
.cc-tag__note { flex: none; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-2); }
.cc-tag--ask .cc-tag__note { color: var(--nk-primary-ink); }
.cc-tag__team {
  flex: none; padding: var(--nk-s-1) var(--nk-s-2); border: 0; border-radius: var(--nk-r-row); cursor: pointer;
  background: color-mix(in srgb, var(--nk-surface-solid) 70%, transparent); color: var(--nk-primary-ink);
  font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); transition: background var(--nk-t-fast) var(--nk-ease);
}
.cc-tag__team:hover, .cc-tag__team.is-open { background: var(--nk-primary-soft); }

.cc-mark {
  position: absolute; left: 0; top: 0; width: var(--cc-mark); height: var(--cc-mark); padding: 0; border: 0; border-radius: 50%;
  pointer-events: auto; cursor: pointer; color: transparent; font-size: 0;
  background: color-mix(in srgb, var(--nk-lit-a) 14%, transparent);
  transition: background var(--nk-t-fast) var(--nk-ease), box-shadow var(--nk-t-fast) var(--nk-ease);
}
.cc-mark:hover { background: color-mix(in srgb, var(--nk-lit-a) 26%, transparent); box-shadow: 0 0 0 var(--nk-stroke) var(--nk-primary); }
.cc-said {
  position: absolute; left: 0; top: 0; max-width: 180px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  padding: 0 var(--nk-s-2); border-radius: var(--nk-r-pill); background: color-mix(in srgb, var(--nk-surface-solid) 82%, transparent);
  color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track);
}
.cc-ask { position: absolute; left: 0; top: 0; z-index: 5; pointer-events: auto; }
.cc-tip {
  position: absolute; left: 0; top: 0; z-index: 6; display: flex; flex-direction: column; gap: 2px;
  padding: var(--nk-s-1) var(--nk-s-3); border-radius: var(--nk-r-row); background: var(--nk-surface-solid); box-shadow: var(--nk-shadow-1);
  white-space: nowrap; pointer-events: none; opacity: 0; transition: opacity var(--nk-t-fast) var(--nk-ease);
}
.cc-tip.is-on { opacity: 1; }
.cc-tip__who { color: var(--nk-ink); font: var(--nk-type-note); font-weight: 500; letter-spacing: var(--nk-type-note-track); }
.cc-tip__what { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }

.cc-tidy { position: absolute; top: var(--nk-s-3); right: var(--nk-s-3); z-index: 4; }
.cc-gate {
  --cc-door: min(var(--cc-door-size), calc(var(--cc-room, 440px) * .4));
  position: absolute; right: var(--nk-s-4); bottom: calc(var(--nk-s-3) + var(--cc-gate-lift, 0px)); z-index: 9000;
  display: flex; flex-direction: column; align-items: center; gap: var(--nk-s-2); pointer-events: none;
  opacity: 0; transition: opacity var(--nk-t-base) var(--nk-ease);
}
.cc-gate.on { opacity: 1; }
.cc-gate__door { position: relative; display: block; width: var(--cc-door); height: var(--cc-door); transform: scale(.7); transform-origin: 50% 75%; transition: transform var(--nk-t-slow) var(--nk-ease); }
.cc-gate.on .cc-gate__door { transform: none; }
.cc-gate.is-near .cc-gate__door { transform: scale(1.05); }
.cc-gate.is-over .cc-gate__door { transform: scale(1.12); }
.cc-gate__mouth { position: absolute; left: 50%; top: calc(var(--cc-door) * .5); width: calc(var(--cc-door) * .66); height: calc(var(--cc-door) * .66); transform: translate(-50%, -50%); }
.cc-gate__word { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }

@media (prefers-reduced-motion: reduce) {
  .cc-cat.is-walking .cc-cat__face > * { animation: none; }
  .cc-cat__face, .cc-tip, .cc-cat, .cc-tag, .cc-pad, .cc-gate, .cc-gate__door { transition: none; }
}
@media (forced-colors: active) {
  .cc-pad { stroke: CanvasText; }
  .cc-mark { border: 1px solid ButtonText; }
}
</style>
