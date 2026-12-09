<template>
  <section
    ref="land"
    class="land"
    :class="{ 'land--loose': territory.loose, 'land--ask-overflow': waiting.length }"
    :style="{ width: `${size.width}px`, height: `${size.height}px` }"
    :data-territory="territory.key"
  >
    <h2 class="land-name" tabindex="-1">{{ territory.name }}</h2>
    <!-- Lines are drawn only while a familiar is held: to whoever it has to do with. -->
    <svg v-if="held" class="lines" aria-hidden="true" data-testid="colony-lines">
      <line
        v-for="other in heldLinks"
        :key="other"
        :x1="`${at(held).x * 100}%`" :y1="`${at(held).y * 100}%`"
        :x2="`${at(other).x * 100}%`" :y2="`${at(other).y * 100}%`"
      />
    </svg>
    <!-- Those a leader started for one commission, with the leader: a team, framed together. -->
    <!-- Styled here and not in the stylesheet: what the first page loads of that is held to a budget. -->
    <div
      v-for="team in teams"
      :key="team.id"
      :style="{ ...TEAM_BOX, left: `${team.left * 100}%`, top: `${team.top * 100}%`, width: `${team.width * 100}%`, height: `${team.height * 100}%` }"
      :data-team="team.id"
      aria-hidden="true"
    >
      <span v-if="!team.leader" :style="TEAM_NAME">{{ t('power.colony.team') }}</span>
    </div>
    <!-- The name of a team with its leader there opens the list the leader shares with it: a secondary button on the frame's
         line, on the paper of the page so the dashes do not run through it. -->
    <el-button
      v-for="team in teams.filter(each => each.leader)"
      :key="`list:${team.id}`"
      size="small"
      :style="{ ...TEAM_TAG, background: openedTeam === team.id ? TEAM_TAG_OPEN : TEAM_TAG.background, left: `calc(${team.left * 100}% + 12px)`, top: `calc(${team.top * 100}% - 11px)` }"
      :data-team-list="team.id"
      :aria-label="t('power.colony.teamTasksOpen')"
      :aria-expanded="openedTeam === team.id"
      @pointerdown.stop
      @click.stop="emit('team', team.id, team.leader!)"
    >
      {{ t('power.colony.team') }} · {{ t('power.colony.teamTasks') }}
    </el-button>
    <button
      v-for="member in shown"
      :key="member.id"
      type="button"
      class="cat"
      :class="[`cat--${member.look}`, { 'cat--waits': WAITS.has(member.look), 'cat--lead': member.leader, 'cat--grabbed': held === member.id }]"
      :style="{ left: `${at(member.id).x * 100}%`, top: `${at(member.id).y * 100}%`, ...(member.look === 'unborn' ? UNBORN : {}) }"
      :data-cat="member.id"
      :data-look="member.look"
      :aria-label="member.look === 'unborn' ? t('power.colony.unbornLabel', { name: member.name }) : t('power.colony.catLabel', { name: member.name, state: stateWord(member.look) })"
      :title="member.look === 'unborn' ? t('power.colony.besideTip') : undefined"
      @pointerdown="member.look === 'unborn' || grab(member.id, $event)"
      @pointermove="drag($event)"
      @pointerup="drop($event)"
      @pointercancel="cancel($event)"
      @keydown="member.look === 'unborn' || nudge(member.id, $event)"
      @click="clicked(member.id, $event)"
    >
      <span v-if="bubble(member)" class="bubble" :class="{ 'bubble--loud': member.look === 'waiting_user' }">{{ bubble(member) }}</span>
      <!-- Each real state keeps its own artwork; one not there yet is drawn as a ghost. -->
      <FamiliarAvatar
        :avatar="member.avatar" :profession="member.profession" :look="member.look" :leader="member.leader" :dragging="held === member.id && draggingArt" :lean="dragLean" :success-cue="member.successCue" :success-enabled="successEnabled !== false"
      />
      <span class="tag" :style="member.look === 'unborn' ? UNBORN_TAG : undefined">{{ member.name }}</span>
    </button>
    <!-- What one that waits for the user asks, above its head and answered there. Beside the familiar's
         own button, not in it: a press in the card neither picks the familiar up nor opens it. -->
    <div
      v-for="member in waiting" :key="`ask:${member.id}`" v-show="held !== member.id"
      :style="{ ...ASK_SPOT, left: `${at(member.id).x * 100}%`, top: `${at(member.id).y * 100}%` }" :data-ask-of="member.id"
    >
      <AsyncAskBubble
        v-if="opened === member.id"
        :id="`colony-question-${member.id}`" :collapsible="true"
        :ask="member.ask!" :name="member.name" :busy="answering?.[member.commission ?? ''] ?? ''" :error="failed?.[member.commission ?? ''] ?? ''"
        :below="askPlacement.card?.spot.below" :room="room" :place="member.commission"
        :style="askStyle(member.id, false)"
        @answer="emit('answer', member.id, $event)" @more="showQuestion(member.id)" @close="closeCard(member.id)" @ready="focusCard(member.id)" @unavailable="unavailableQuestion(member.id, $event)"
      />
      <!-- Questions stay compact until explicitly opened. -->
      <button
        v-show="askPlacement.card?.id !== member.id" type="button" :style="{ ...ASK_LABEL, ...askStyle(member.id, true) }" data-testid="ask-label" :data-ask-label="member.id"
        :aria-label="t('power.colony.askLabel', { name: member.name })" :aria-controls="opened === member.id ? `colony-question-${member.id}` : undefined" :aria-expanded="askPlacement.card?.id === member.id" @pointerdown.stop @click.stop="openCard(member.id, $event)"
      >{{ t('power.colony.waitingBubble') }}</button>
    </div>
    <!-- A local, keyboard-accessible question entrance when the ellipse has no clear label slot. -->
    <div v-if="fallbackAsks.length" class="ask-overflow">
      <button
        v-for="member in fallbackAsks" :key="member.id" type="button" :data-ask-fallback="member.id"
        :aria-label="t('power.colony.askLabel', { name: member.name })" @pointerdown.stop @click.stop="showQuestion(member.id)"
      >{{ member.name }} · {{ t('power.colony.waitingBubble') }}</button>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { BoardAsk } from '@/api/console'
import type { GivenAnswer } from '../ask'
import type { CatLook } from './activity'
import { defaultSpots, intoTerritory, inTerritory, keepSpots, keptSpots, territorySize } from './layout'
import type { Spot } from './layout'
import { useAskPlacement } from './useAskPlacement'
import AsyncAskBubble from './AsyncAskBubble.vue'
import FamiliarAvatar from './FamiliarAvatar.vue'

/** One familiar as the colony draws it. */
export interface ColonyMember {
  id: string
  name: string
  avatar: string
  /** The original profession of a shadow, used only for its costume. */
  profession?: string
  /** A newly observed successful delivery; never inferred from returning to idle. */
  successCue?: string
  leader: boolean
  parent: string | null
  look: CatLook
  /** What it said a moment ago; shown above it. */
  said: string
  /** Not there at the moment shown (while what happened is replayed). */
  hidden: boolean
  /** The same for a leader and those it started for the commission it has in hand. */
  team?: string | null
  /** What it asks the user as things stand now, and the commission that asks; not while what happened is replayed. */
  ask?: BoardAsk | null
  commission?: string | null
}

export interface Territory {
  key: string
  name: string
  loose: boolean
  members: ColonyMember[]
}

const props = withDefaults(defineProps<{
  territory: Territory
  /** Whom each familiar has to do with besides the one that started it: whom it waits for, who waits for it. */
  links?: Record<string, string[]>
  /** Whether a familiar that is dropped at `[data-colony-gate]` is sent away. */
  canDismiss?: boolean
  /** Disable live success feedback while replaying history, including animations already playing. */
  successEnabled?: boolean
  /** Set when the familiars are to be put back where they stand by default. */
  tidy?: number
  /** By the commission that asks: with which button its question is being answered, and why an answer was not taken. */
  answering?: Record<string, string>
  failed?: Record<string, string>
  /** Optional host-persisted spot coordinates (0..1) keyed by familiar id. */
  hostPositions?: Record<string, Spot>
  openedAsk?: string
  /** The team whose list is shown below the colony, if any. */
  openedTeam?: string | null
}>(), { successEnabled: true })
const emit = defineEmits<{
  open: [id: string]; dismiss: []; holding: [held: boolean]
  /** The list a team shares is asked for: the team, and its leader. */
  team: [team: string, leader: string]
  /** A question was answered above a familiar's head; or the whole of it is asked for. */
  answer: [id: string, given: GivenAnswer]; ask: [id: string]
  openAsk: [id: string]
  askSpace: [id: string, top: number, bottom: number]
  /** Emitted whenever user drags, nudges, or tidies this territory so the host can persist coordinates. */
  layoutChanged: [territory: string, spots: Record<string, Spot>, present: string[], cleared: boolean, changedIds: string[]]
}>()
const { t, te } = useI18n()

const land = ref<HTMLElement | null>(null)
const placed = reactive<Record<string, Spot>>({})
// How far each idle familiar has strolled from where it stands.
const stroll = reactive<Record<string, Spot>>({})
const held = ref('')
const draggingArt = ref(false)
const dragLean = ref(0)
let moved = false
let start: { x: number; y: number } | null = null
// Where the one that is held was put by the user before it was picked up; null: nowhere.
let from: Spot | null = null
// The pointer it was picked up with: another finger on the screen is no part of it.
let pointer: number | null = null
let timer: ReturnType<typeof setInterval> | null = null
const STROLL_MS = 2800
const STROLL_REACH = 0.05

const shown = computed(() => props.territory.members.filter(member => !member.hidden))
/** Those whose question is shown above them. Not the one that is held: it is being carried about. */
const waiting = computed(() => shown.value.filter(member => member.look === 'waiting_user' && member.ask && member.commission))
const asking = computed(() => waiting.value.filter(member => held.value !== member.id))
const size = computed(() => territorySize(props.territory.members.length))
const standing = computed(() => defaultSpots(props.territory.members))

const byId = computed(() => new Map(props.territory.members.map(member => [member.id, member])))

function home(id: string): Spot {
  const own = placed[id]
  if (own) return own
  const spot = standing.value[id] ?? { x: 0.5, y: 0.5 }
  // The one that would be opened beside a busy one stands by it where the user put that one: it is
  // told apart from the others only by where it stands. (Not put anywhere by the user itself.)
  const member = byId.value.get(id)
  const by = member?.look === 'unborn' && member.parent ? placed[member.parent] : undefined
  const was = member?.parent ? standing.value[member.parent] : undefined
  if (!by || !was) return spot
  const { x, y } = { x: spot.x - was.x, y: spot.y - was.y }
  // Where that would be outside, as far on another side of it: brought back to the edge, it would
  // stand on the busy one put there, and cover it. The other way first, then across.
  for (const [dx, dy] of [[x, y], [-x, -y], [y, -x], [-y, x]] as const) {
    const there = { x: by.x + dx, y: by.y + dy }
    if (inTerritory(there)) return there
  }
  return intoTerritory({ x: by.x + x, y: by.y + y })
}
function at(id: string): Spot {
  const base = home(id)
  const off = held.value === id ? undefined : stroll[id]
  return off ? { x: base.x + off.x, y: base.y + off.y } : base
}

// How far a team's frame reaches beyond the middles of those in it, as parts of the territory: a
// familiar is drawn about 92 pixels wide, with its name below it.
const TEAM_PAD_X = 0.09
const TEAM_PAD_Y = 0.16
const TEAM_BOX = {
  position: 'absolute', border: '1.5px dashed var(--el-color-primary-light-5)', borderRadius: '16px',
  background: 'var(--el-color-primary-light-9)', pointerEvents: 'none',
} as const
const TEAM_TAG = { position: 'absolute', zIndex: 1, height: '22px', margin: 0, padding: '0 10px', fontSize: '12px', background: 'var(--nk-surface-solid)' } as const
// While its list is open: the soft wash of the primary over the same paper.
const TEAM_TAG_OPEN = 'linear-gradient(var(--nk-primary-soft) 0 0), var(--nk-surface-solid)'
const TEAM_NAME = {
  position: 'absolute', top: '-9px', left: '12px', padding: '0 6px', fontSize: '12px', lineHeight: '16px',
  color: 'var(--nk-primary-ink)', background: 'var(--nk-surface-solid)', borderRadius: '8px', whiteSpace: 'nowrap',
} as const
// Waiting states share the warning border while keeping their distinct artwork.
const WAITS = new Set<CatLook>(['waiting_user', 'held', 'unlanded', 'unborn'])
// One that would be opened, should the user say so: not picked up nor moved with the keys (it stands by
// the busy one) but pressed, faded, its name framed in dashes. What it asks is said when it is pointed at, not above it: it stands close below the one it
// would work beside, whose name a bubble would cover. Styled here and not in the stylesheet, as the teams are.
// Where a question is shown: a point at the middle of the familiar, the card standing on it. Above the others.
const ASK_SPOT = { position: 'absolute', width: '0', height: '0', zIndex: 3 } as const
// As wide as `AskBubble` draws itself.
const CARD_WIDTH = 216
const ASK_LABEL = {
  position: 'absolute', left: '50%', transform: 'translateX(-50%)', padding: '0 8px', font: 'inherit', fontSize: '12px', fontWeight: '500',
  lineHeight: '1.6', whiteSpace: 'nowrap', cursor: 'pointer', color: 'var(--nk-warn)', border: '1px solid var(--nk-warn)',
  borderRadius: '999px', background: 'var(--nk-warn-soft)',
} as const
const UNBORN = { cursor: 'pointer' } as const
const UNBORN_TAG = { borderStyle: 'dashed' } as const
/** The teams of two or more that are there now, each with the box that holds those in it, and its leader if that is there. */
const teams = computed(() => {
  const by = new Map<string, Spot[]>()
  const leaders = new Map<string, string>()
  for (const member of shown.value) {
    if (!member.team) continue
    by.set(member.team, [...(by.get(member.team) ?? []), home(member.id)])
    if (member.leader) leaders.set(member.team, member.id)
  }
  return [...by.entries()]
    .filter(([, spots]) => spots.length > 1)
    .map(([id, spots]) => {
      const left = Math.max(0, Math.min(...spots.map(spot => spot.x)) - TEAM_PAD_X)
      const top = Math.max(0, Math.min(...spots.map(spot => spot.y)) - TEAM_PAD_Y)
      const right = Math.min(1, Math.max(...spots.map(spot => spot.x)) + TEAM_PAD_X)
      const bottom = Math.min(1, Math.max(...spots.map(spot => spot.y)) + TEAM_PAD_Y)
      return { id, left, top, width: right - left, height: bottom - top, leader: leaders.get(id) ?? null }
    })
})

const heldLinks = computed(() => {
  const id = held.value
  if (!id) return []
  const here = new Set(shown.value.map(member => member.id))
  const mine = props.territory.members.find(member => member.id === id)
  const related = new Set<string>(props.links?.[id] ?? [])
  if (mine?.parent) related.add(mine.parent)
  for (const member of props.territory.members) if (member.parent === id) related.add(member.id)
  related.delete(id)
  return [...related].filter(other => here.has(other))
})

const localOpened = ref('')
const opened = computed({ get: () => props.openedAsk ?? localOpened.value, set: (id: string) => { localOpened.value = id; emit('openAsk', id) } })
type QuestionIdentity = { id: string; commission: string | null | undefined; question: string | undefined }
type InitialFocus = QuestionIdentity & { ready: boolean; entrance: HTMLElement | null; dragOwner: HTMLElement | null }
type DragFocus = QuestionIdentity & { element: HTMLElement }
let initialFocus: InitialFocus | null = null
let dragFocus: DragFocus | null = null
watch(opened, id => {
  dragFocus = null
  if (initialFocus?.id === id) return
  initialFocus = newInitialFocus(id, document.activeElement)
}, { flush: 'sync', immediate: true })
function newInitialFocus(id: string, entrance: EventTarget | null): InitialFocus | null {
  const member = waiting.value.find(member => member.id === id)
  const owner = entrance instanceof HTMLElement && land.value?.contains(entrance) &&
    (entrance.dataset.askLabel === id || entrance.dataset.askFallback === id) ? entrance : null
  return member ? { id, commission: member.commission, question: member.ask?.id, ready: false, entrance: owner, dragOwner: null } : null
}
function ownsInitialFocus(pending: InitialFocus, focused: EventTarget | null) {
  return focused === document.body || focused === pending.entrance || focused === pending.dragOwner
}
function changedFocus(event: FocusEvent) {
  // Once the user chooses another control, returning to body must not revive this request.
  if (initialFocus && !ownsInitialFocus(initialFocus, event.target)) initialFocus = null
}
// As wide as the territory is drawn: narrower than it asks to be where the page has less room.
const width = computed(() => drawn.value || size.value.width)
/** How wide a card may be: no wider than the territory, where that is narrower than a card. */
const room = computed(() => Math.min(CARD_WIDTH, Math.max(0, width.value - 4)))
const { placement: askPlacement, measure: measureAsks, style: askStyle } = useAskPlacement({
  land, members: shown, asking, opened, held, origin: at, size: () => size.value,
  noRoom: showQuestion,
})
const fallbackAsks = computed(() => asking.value.filter(member => askPlacement.value.fallbacks.includes(member.id) && askPlacement.value.card?.id !== member.id))
watch(askPlacement, async placement => {
  const focused = document.activeElement
  if (!(focused instanceof HTMLButtonElement) || !land.value?.contains(focused)) return
  const id = focused.dataset.askFallback ?? focused.dataset.askLabel
  if (!id || placement.card?.id === id) return
  const replaced = focused.dataset.askFallback
    ? Boolean(placement.labels[id])
    : placement.fallbacks.includes(id)
  if (!replaced) return
  await nextTick()
  // Only replace the entrance that held focus; a newly focused control takes precedence.
  if (document.activeElement !== focused && document.activeElement !== document.body) return
  if (askPlacement.value.card?.id !== id) focusQuestionEntrance(id, focused)
})
watch(() => askPlacement.value.card, card => {
  if (card) emit('askSpace', card.id, Math.max(18, Math.ceil(8 - card.spot.top)), Math.max(18, Math.ceil(card.spot.bottom - size.value.height + 8)))
})
watch([held, () => askPlacement.value.card], () => {
  if (initialFocus?.ready) void completeInitialFocus(initialFocus)
  if (dragFocus && !held.value) void restoreDragFocus(dragFocus)
})
function showQuestion(id: string) { initialFocus = null; dragFocus = null; opened.value = ''; emit('ask', id) }
function unavailableQuestion(id: string, question: string | undefined) {
  if (opened.value === id && waiting.value.some(member => member.id === id && member.ask?.id === question)) showQuestion(id)
}
async function openCard(id: string, event: MouseEvent) {
  dragFocus = null
  initialFocus = newInitialFocus(id, event.currentTarget)
  opened.value = id
  await nextTick()
  await measureAsks()
}
async function focusCard(id: string) {
  const pending = initialFocus
  if (!pending || pending.id !== id) return
  pending.ready = true
  await completeInitialFocus(pending)
}
function currentQuestion(pending: QuestionIdentity) {
  return opened.value === pending.id && held.value !== pending.id &&
    waiting.value.some(member => member.id === pending.id && member.commission === pending.commission && member.ask?.id === pending.question)
}
function currentInitialFocus(pending: InitialFocus) {
  return initialFocus === pending && currentQuestion(pending)
}
async function completeInitialFocus(pending: InitialFocus) {
  await nextTick()
  if (!currentInitialFocus(pending)) return
  await measureAsks()
  await nextTick()
  if (!currentInitialFocus(pending) || askPlacement.value.card?.id !== pending.id) return
  if (!ownsInitialFocus(pending, document.activeElement)) {
    initialFocus = null
    return
  }
  const card = [...land.value?.querySelectorAll<HTMLElement>('[data-ask-of]') ?? []].find(el => el.dataset.askOf === pending.id)
  const button = card?.querySelector<HTMLButtonElement>('[data-testid="bubble-close"]')
  button?.focus({ preventScroll: true })
  if (button && document.activeElement === button) initialFocus = null
}
async function restoreDragFocus(pending: DragFocus) {
  await nextTick()
  if (dragFocus !== pending || !currentQuestion(pending)) return
  await measureAsks()
  await nextTick()
  if (dragFocus !== pending || !currentQuestion(pending) || askPlacement.value.card?.id !== pending.id) return
  dragFocus = null
  // Hiding the card drops its focus to body. A new control chosen meanwhile takes precedence.
  if (document.activeElement === document.body && pending.element.isConnected) {
    pending.element.focus({ preventScroll: true })
  }
}
function focusQuestionEntrance(id: string, previous?: HTMLElement) {
  const label = askPlacement.value.labels[id] && askPlacement.value.card?.id !== id
    ? [...land.value?.querySelectorAll<HTMLButtonElement>('[data-ask-label]') ?? []].find(el => el.dataset.askLabel === id)
    : undefined
  const fallback = [...land.value?.querySelectorAll<HTMLButtonElement>('[data-ask-fallback]') ?? []].find(el => el.dataset.askFallback === id)
  const entrance = label ?? fallback
  const pending = initialFocus
  // Automatic replacement keeps ownership of this question; cancelled requests stay cancelled.
  if (entrance && pending && pending.entrance === previous && pending.id === id && currentInitialFocus(pending)) {
    pending.entrance = entrance
  }
  entrance?.focus({ preventScroll: true })
  return Boolean(entrance)
}
async function closeCard(id: string) {
  initialFocus = null
  dragFocus = null
  opened.value = ''
  await nextTick()
  await measureAsks()
  await nextTick()
  if (!opened.value) focusQuestionEntrance(id)
}
function escapeCard(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing || event.keyCode === 229) return
  if (!(event.target instanceof Node) || !land.value?.contains(event.target)) return
  if (!asking.value.some(member => member.id === opened.value)) return
  event.preventDefault()
  void closeCard(opened.value)
}
watch([asking, opened], () => { void nextTick(measureAsks) })
watch(() => waiting.value.map(member => `${member.id}|${member.commission}|${member.ask?.id}`), async (now, before) => {
  const focused = document.activeElement
  const focusedCard = focused instanceof HTMLElement && land.value?.contains(focused) ? focused.closest<HTMLElement>('[data-ask-of]') : null
  const id = opened.value || focusedCard?.dataset.askOf || ''
  const was = before?.find(key => key.startsWith(`${id}|`))
  if (!was || now.includes(was)) return
  const card = [...land.value?.querySelectorAll<HTMLElement>('[data-ask-of]') ?? []].find(el => el.dataset.askOf === id)
  const restore = focused instanceof HTMLElement && card?.contains(focused)
  initialFocus = null
  dragFocus = null
  opened.value = ''
  await nextTick()
  await measureAsks()
  await nextTick()
  if (restore && !opened.value && (document.activeElement === document.body || document.activeElement === focused)) {
    if (!focusQuestionEntrance(id)) land.value?.querySelector<HTMLElement>('.land-name')?.focus({ preventScroll: true })
  }
})
function stateWord(look: CatLook): string {
  const key = `power.home.states.${look}`
  return te(key) ? t(key) : look
}
function bubble(member: ColonyMember): string {
  if (member.look !== 'waiting_user') return member.said
  // What it asks is shown above it with the ways to answer; where that is not known, that it waits.
  return member.ask && member.commission ? '' : t('power.colony.waitingBubble')
}

function spotOf(event: PointerEvent): Spot | null {
  const box = land.value?.getBoundingClientRect()
  if (!box || !box.width || !box.height) return null
  return { x: (event.clientX - box.left) / box.width, y: (event.clientY - box.top) / box.height }
}
function overGate(event: PointerEvent): boolean {
  const gate = document.querySelector('[data-colony-gate]')?.getBoundingClientRect()
  return Boolean(
    gate && event.clientX >= gate.left && event.clientX <= gate.right && event.clientY >= gate.top && event.clientY <= gate.bottom,
  )
}

function grab(id: string, event: PointerEvent) {
  if (event.button !== 0) return
  if (held.value && pointer !== null && event.pointerId !== pointer) return
  const focused = document.activeElement
  if (initialFocus?.id === id && ownsInitialFocus(initialFocus, focused) && event.currentTarget instanceof HTMLElement) {
    initialFocus.dragOwner = event.currentTarget
  }
  const member = waiting.value.find(member => member.id === id)
  const card = focused instanceof HTMLElement ? focused.closest<HTMLElement>('[data-ask-of]') : null
  dragFocus = member && opened.value === id && card?.dataset.askOf === id && land.value?.contains(card)
    ? { id, commission: member.commission, question: member.ask?.id, element: focused as HTMLElement }
    : null
  // Keep the familiar's default pointer focus from replacing the hidden card's saved focus.
  if (dragFocus) event.preventDefault()
  start = { x: event.clientX, y: event.clientY }
  moved = false
  held.value = id
  from = placed[id] ? { ...placed[id] } : null
  pointer = event.pointerId
  ;(event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId)
}
function drag(event: PointerEvent) {
  if (!held.value || !start || event.pointerId !== pointer) return
  // A press that barely moves is a click, not a drag.
  if (!moved && Math.hypot(event.clientX - start.x, event.clientY - start.y) < 5) return
  if (!moved) {
    moved = true
    draggingArt.value = true
    emit('holding', true)
  }
  dragLean.value = Math.max(-12, Math.min(12, (event.clientX - start.x) * 0.15))
  const spot = spotOf(event)
  if (spot) placed[held.value] = { x: Math.min(1, Math.max(0, spot.x)), y: Math.min(1, Math.max(0, spot.y)) }
}
function drop(event: PointerEvent) {
  const id = held.value
  if (!id || event.pointerId !== pointer) return
  if (moved) {
    if (props.canDismiss && overGate(event)) {
      // Back to where it stood, put there by the user or not: the user may still say no.
      if (from) placed[id] = from
      else delete placed[id]
      keepSpots(props.territory.key, { ...placed }, props.territory.members.map(member => member.id))
      emit('dismiss')
    } else {
      // Dropped outside the territory, it stands at its edge.
      placed[id] = intoTerritory(placed[id] ?? home(id))
      delete stroll[id]
      userEditedIds.add(id)
      keep(false, [id])
    }
  }
  letGo()
}
/** The drag is called off (by the browser, or because what was held is not there any more): as if it had not begun. */
function cancel(event?: PointerEvent) {
  const id = held.value
  if (!id || (event && event.pointerId !== pointer)) return
  if (moved) {
    if (deferredHeldHostPos && deferredHeldHostPos.id === id && !userEditedIds.has(id)) {
      if (deferredHeldHostPos.spot === null) delete placed[id]
      else placed[id] = deferredHeldHostPos.spot
      deferredHeldHostPos = null
    } else if (from) {
      placed[id] = from
    } else {
      delete placed[id]
    }
    // Where another one was put with the keys meanwhile was kept with where this one was
    // dragged to: refresh localStorage without treating the cancelled drag as a host edit.
    keepSpots(props.territory.key, { ...placed }, props.territory.members.map(member => member.id))
    pendingCacheSync = false
  }
  letGo()
}
let deferredHeldHostPos: { id: string; spot: Spot | null } | null = null
let pendingCacheSync = false

function letGo() {
  const releasedId = held.value
  if (moved) {
    emit('holding', false)
    // The click that ends a drag comes before this; where none comes, the next one is not taken for it.
    setTimeout(() => { moved = false }, 0)
  }
  held.value = ''
  draggingArt.value = false
  start = null
  pointer = null
  let syncCache = pendingCacheSync
  if (deferredHeldHostPos && deferredHeldHostPos.id === releasedId && !userEditedIds.has(releasedId)) {
    if (deferredHeldHostPos.spot === null) delete placed[releasedId]
    else placed[releasedId] = deferredHeldHostPos.spot
    syncCache = true
  }
  deferredHeldHostPos = null
  if (syncCache) {
    pendingCacheSync = false
    const present = props.territory.members.map(member => member.id)
    keepSpots(props.territory.key, { ...placed }, present)
  }
}
function clicked(id: string, event: MouseEvent) {
  // The click that ends a drag opens nothing.
  if (moved) {
    moved = false
    event.preventDefault()
    return
  }
  emit('open', id)
}
/** Arrow keys move the familiar that has the focus: arranging them does not need a mouse. */
function nudge(id: string, event: KeyboardEvent) {
  const steps: Record<string, Spot> = {
    ArrowLeft: { x: -0.03, y: 0 }, ArrowRight: { x: 0.03, y: 0 }, ArrowUp: { x: 0, y: -0.03 }, ArrowDown: { x: 0, y: 0.03 },
  }
  const step = steps[event.key]
  if (!step) return
  event.preventDefault()
  const from = home(id)
  placed[id] = intoTerritory({ x: from.x + step.x, y: from.y + step.y })
  delete stroll[id]
  userEditedIds.add(id)
  keep(false, [id])
}

// Members moved or tidied by the user during this mount: never overwritten by a later host GET.
const userEditedIds = new Set<string>()

function keep(cleared = false, changedIds?: string[]) {
  const present = props.territory.members.map(member => member.id)
  const snapshot = { ...placed }
  keepSpots(props.territory.key, snapshot, present)
  emit('layoutChanged', props.territory.key, snapshot, present, cleared, changedIds ?? (cleared ? present : Object.keys(snapshot)))
}

function applySaved(key: string) {
  const editedSpots: Record<string, Spot | null> = {}
  for (const id of userEditedIds) editedSpots[id] = placed[id] ?? null
  for (const id of Object.keys(placed)) delete placed[id]
  if (props.hostPositions === undefined) {
    Object.assign(placed, keptSpots(key))
  } else {
    // Authoritative host layout is loaded: populate from host response, dropping stale localStorage entries.
    for (const [id, spot] of Object.entries(props.hostPositions)) {
      if (!userEditedIds.has(id) && spot && Number.isFinite(spot.x) && Number.isFinite(spot.y)) {
        placed[id] = intoTerritory(spot)
      }
    }
  }
  for (const [id, spot] of Object.entries(editedSpots)) {
    if (spot) placed[id] = spot
    else delete placed[id]
  }
  if (props.hostPositions !== undefined) {
    const present = props.territory.members.map(member => member.id)
    keepSpots(key, { ...placed }, present)
  }
}

function strollOn() {
  if (document.hidden || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return
  for (const member of shown.value) {
    if (member.look !== 'idle' || held.value === member.id) {
      delete stroll[member.id]
      continue
    }
    if (Math.random() < 0.5) continue
    const off = { x: (Math.random() * 2 - 1) * STROLL_REACH, y: (Math.random() * 2 - 1) * STROLL_REACH }
    const base = home(member.id)
    // Never out of its territory.
    if (inTerritory({ x: base.x + off.x, y: base.y + off.y })) stroll[member.id] = off
  }
}

watch(() => props.territory.key, key => {
  applySaved(key)
}, { immediate: true })
watch(() => props.hostPositions, host => {
  if (host === undefined) return
  const present = props.territory.members.map(member => member.id)
  let changed = false
  for (const [id, spot] of Object.entries(host)) {
    if (!spot || !Number.isFinite(spot.x) || !Number.isFinite(spot.y)) continue
    if (userEditedIds.has(id)) continue
    const clamped = intoTerritory(spot)
    if (held.value === id) {
      // Protect the currently dragged familiar while still merging all untouched members right away.
      deferredHeldHostPos = { id, spot: clamped }
      continue
    }
    placed[id] = clamped
    changed = true
  }
  // Reconcile removals (e.g. tidied on another device): clear cached positions absent from authoritative host layout.
  for (const id of Object.keys(placed)) {
    if (userEditedIds.has(id)) continue
    const hostSpot = host[id]
    if (hostSpot && Number.isFinite(hostSpot.x) && Number.isFinite(hostSpot.y)) continue
    if (held.value === id) {
      deferredHeldHostPos = { id, spot: null }
      continue
    }
    delete placed[id]
    changed = true
  }
  if (changed) {
    if (!held.value) {
      keepSpots(props.territory.key, { ...placed }, present)
      pendingCacheSync = false
    } else {
      pendingCacheSync = true
    }
  }
})
watch(() => props.tidy, () => {
  const present = props.territory.members.map(member => member.id)
  for (const id of present) userEditedIds.add(id)
  for (const id of Object.keys(placed)) delete placed[id]
  for (const id of Object.keys(stroll)) delete stroll[id]
  keep(true, present)
})

// How wide the territory is drawn, kept up with the page: 0 until it is known.
const drawn = ref(0)
let watching: ResizeObserver | null = null
onMounted(() => {
  document.addEventListener('keydown', escapeCard)
  document.addEventListener('focusin', changedFocus, true)
  timer = setInterval(strollOn, STROLL_MS)
  if (!land.value || typeof ResizeObserver === 'undefined') return
  watching = new ResizeObserver(() => { drawn.value = land.value?.clientWidth ?? 0; measureAsks() })
  watching.observe(land.value)
  drawn.value = land.value.clientWidth
})
// The one that is held went away (its project was put away elsewhere): the drag is over, and whoever was told of it is told.
watch(shown, members => { if (held.value && !members.some(member => member.id === held.value)) cancel() })
onBeforeUnmount(() => {
  initialFocus = null
  dragFocus = null
  document.removeEventListener('keydown', escapeCard)
  document.removeEventListener('focusin', changedFocus, true)
  if (timer) clearInterval(timer)
  watching?.disconnect()
  cancel()
})
</script>

<style scoped>
.land { position: relative; flex: none; max-width: 100%; border-radius: 50%; border: 1.5px dashed var(--nk-line); background: var(--nk-surface-2); touch-action: none; user-select: none; }
.land--loose { border-style: dotted; }
.land--ask-overflow { margin-bottom: 56px; }
.ask-overflow { position: absolute; top: calc(100% + 6px); left: 0; right: 0; display: flex; flex-wrap: wrap; justify-content: center; gap: 4px; max-height: 48px; overflow: auto; }
.ask-overflow button { max-width: 100%; padding: 1px 7px; font: inherit; font-size: var(--nk-fs-xs); border: 1px solid var(--nk-warn); border-radius: var(--nk-r-pill); cursor: pointer; overflow-wrap: anywhere; }
.ask-overflow button:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: -2px; }
.land-name, .tag, .bubble { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; background: var(--nk-surface-solid); }
.land-name { position: absolute; top: 6px; left: 50%; transform: translateX(-50%); margin: 0; padding: 0 10px; font-size: var(--nk-fs-sm); font-weight: 500; max-width: 70%; color: var(--nk-ink-2); border-radius: var(--nk-r-row); }
.lines { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
.lines line { stroke: var(--nk-primary); stroke-width: 2; stroke-dasharray: 5 5; }
.cat { position: absolute; transform: translate(-50%, -50%); display: flex; flex-direction: column; align-items: center; width: 92px; padding: 0; border: 0; background: none; font: inherit; color: inherit; text-align: center; cursor: grab; transition: left 2.4s ease-in-out, top 2.4s ease-in-out; }
.cat--grabbed { cursor: grabbing; transition: none; z-index: 2; }
.cat:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: 2px; border-radius: var(--nk-r-row); }
.tag, .bubble { padding: 0 7px; font-size: var(--nk-fs-xs); line-height: 1.6; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-pill); }
.tag { display: inline-block; max-width: 100%; }
.cat--working .tag { border-color: var(--nk-ok); color: var(--nk-ok); }
.cat--waits .tag { border-color: var(--nk-warn); color: var(--nk-warn); }
.bubble { position: absolute; left: 50%; bottom: 100%; transform: translateX(-50%); max-width: 180px; }
.ask-overflow button, .bubble--loud { border-color: var(--nk-warn); background: var(--nk-warn-soft); color: var(--nk-warn); }
.bubble--loud { font-weight: 500; }
@media (prefers-reduced-motion: reduce) { .cat { transition: none; } }
</style>
