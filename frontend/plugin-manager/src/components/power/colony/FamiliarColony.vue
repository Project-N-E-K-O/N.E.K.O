<template>
  <section class="colony" data-testid="familiar-colony">
    <p v-if="error" class="notice notice--warn nk-accent-card nk-accent-card--warn" role="status" data-testid="board-error">{{ error }}</p>
    <div v-else-if="loaded && !lands.length" class="notice" data-testid="board-empty">
      <strong>{{ t('power.home.empty') }}</strong>
      <span class="muted">{{ t('power.home.emptyHint') }}</span>
    </div>

    <p v-if="said" class="notice notice--warn nk-accent-card nk-accent-card--warn" role="status" data-testid="colony-ask-notice">{{ said }}</p>
    <!-- Whoever waits for the user is said first, and answered from here. -->
    <ul v-if="position === null && (waiting.length || besides.length)" class="waiting" data-testid="colony-waiting">
      <li v-for="card in waiting" :key="card.id" class="nk-accent-card nk-accent-card--warn" :data-waiting="card.id">
        <span class="who">{{ nameOfCard(card) }}</span>
        <span class="what">{{ card.commission?.ask ? askSummary(card.commission.ask, t, te) : card.commission?.title }}</span>
        <el-button type="primary" plain size="small" @click="asking = card.id">{{ t('power.colony.answer') }}</el-button>
      </li>
      <!-- Whether another is to do what waits for a busy one: at no familiar yet, said by the busy one. -->
      <li v-for="item in besides" :key="item.id" class="nk-accent-card nk-accent-card--warn" :data-beside="item.id">
        <span class="who">{{ item.leader ? item.project : t('power.colony.besideWho', { name: nameOf(item.beside) }) }}</span>
        <span class="what">{{ askSummary(item.ask, t, te) }}</span>
        <el-button type="primary" plain size="small" @click="asking = BESIDE_KEY + item.id">{{ t('power.colony.answer') }}</el-button>
      </li>
    </ul>

    <template v-if="lands.length">
      <div class="tools">
        <span class="tally" data-testid="board-tally">
          <span>{{ t('power.home.working', { count: tally.working }) }}</span>
          <span :class="{ loud: tally.waiting > 0 }">{{ t('power.home.waiting', { count: tally.waiting }) }}</span>
        </span>
        <span class="grow" />
        <el-button size="small" data-testid="colony-tidy" @click="tidy += 1">{{ t('power.colony.tidy') }}</el-button>
      </div>

      <div class="field nk-card" data-testid="colony-field" :style="{ paddingTop: `${askSpace.top}px`, paddingBottom: `${askSpace.bottom}px` }">
        <ColonyTerritory
          v-for="land in lands"
          :key="land.key"
          :territory="land"
          :links="links"
          :can-dismiss="!land.loose && position === null"
          :success-enabled="position === null"
          :tidy="tidy"
          :answering="answering"
          :failed="failed"
          :host-positions="hostLayoutLoaded ? hostPositions : undefined"
          :opened-ask="openedAsk"
          :opened-team="shownTeamId"
          @open-ask="openedAsk = $event"
          @team="toggleTeam"
          @ask-space="reserveAskSpace"
          @open="open(land, $event)"
          @answer="answerAbove"
          @ask="asking = $event"
          @dismiss="parting = land.name"
          @holding="onHolding"
          @layout-changed="onLayoutChanged"
        />
        <div class="gate" :class="{ on: holding && position === null }" data-colony-gate data-testid="colony-gate">{{ t('power.colony.gate') }}</div>
      </div>
      <p class="muted hint">{{ t('power.colony.hint') }}</p>
      <!-- Below the colony, where the name of a team was pressed: the list it shares, as it stands now. -->
      <Transition name="team-tasks">
        <TeamTaskPanel
          v-if="teamLeader"
          :leader="teamLeader" :members="teamMembers" :member-commissions="teamMemberCommissions" :title="nameOfCard(teamLeader)" :replay-at="replayAt"
          @close="shownLeader = null"
        />
      </Transition>
    </template>

    <!-- What happened can be looked at with nobody left as well: those who took part come back while it is replayed. -->
    <!-- Said with nobody there and nothing read as well: nothing to replay is not the same as nothing that could be read. -->
    <p v-if="timelineError" class="muted" role="status" data-testid="timeline-error">{{ timelineError }}</p>
    <template v-if="lands.length || entries.length">
      <div class="replay" data-testid="colony-replay">
        <el-button size="small" :disabled="!entries.length" data-testid="replay-play" @click="togglePlay">
          {{ playing ? t('power.colony.pause') : t('power.colony.replay') }}
        </el-button>
        <input
          type="range" min="0" :max="Math.max(0, entries.length - 1)" :value="position ?? Math.max(0, entries.length - 1)"
          :disabled="entries.length < 2" :aria-label="t('power.colony.moment')" data-testid="replay-slider"
          @input="seek(Number(($event.target as HTMLInputElement).value))"
        >
        <span class="muted moment" data-testid="replay-moment">{{ momentLabel }}</span>
        <el-button v-if="position !== null" size="small" data-testid="replay-now" @click="toNow">{{ t('power.colony.now') }}</el-button>
        <el-button v-else-if="!whole && !dropped && wholeFits && entries.length" size="small" data-testid="replay-whole" @click="fromBeginning">
          {{ t('power.colony.fromBeginning') }}
        </el-button>
      </div>
      <!-- More happened than is held: reading from the beginning would end with the same latest ones, so it is said and not offered. -->
      <p v-if="dropped || !wholeFits" class="muted" data-testid="timeline-capped">{{ t('power.activity.onlyLatest', { count: KEPT_ENTRIES }) }}</p>
      <p v-if="gone && position !== null" class="muted" role="status" data-testid="replay-gone">{{ t('power.colony.momentGone') }}</p>

      <h2 class="feed-title">{{ t('power.activity.title') }}</h2>
      <ActivityFeed :entries="entries" :current="position" :name-of="nameOf" :team-now="teamNow" :loading="timelineLoading" @pick="seek" />
    </template>

    <!-- Loaded when first needed: what a dialog is drawn with is not part of the first page. -->
    <ColonyDialogs
      v-if="dialogs"
      :asking="asked" :parting="parting" :busy="busy" :error="actionError"
      @answer="answer" @part="part" @close-ask="asking = ''" @close-part="parting = ''"
    />
  </section>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { archiveProject, getColonyLayout, getWaits, saveColonyLayout } from '@/api/console'
import type { BoardAsk, BoardCard, ColonyLayoutPosition } from '@/api/console'
import { answeringAs, describeAnswerError, rememberAsks, saysSomething } from '../ask'
import { askSummary } from '../ask'
import type { GivenAnswer } from '../ask'
import { sendAnswer, useAskAnswers } from '../useAskAnswers'
import { describeConsoleError, familiarLook, familiarName } from '../powerFormat'
import ActivityFeed from './ActivityFeed.vue'
import { SAID_SECONDS, clockTime, firstSeen, ghostsOf, sceneAt } from './activity'
import { useDeliveryCues } from './useDeliveryCues'
import { originalProfession, professionOf, sourceProfession } from './figure/familiarIdentity'
import ColonyTerritory from './ColonyTerritory.vue'
import type { ColonyMember, Territory } from './ColonyTerritory.vue'
import { createPendingEditToken, enqueueHostLayoutSave, readPendingHostEdits, writePendingHostEdits } from './layout'
import type { PendingHostEdit, Spot } from './layout'
import { BESIDE_KEY, useBesideAsks } from './useBesideAsks'
import { TeamTaskPanel } from './teamLazy'
import { teamCommissions } from './teamScope'
import { useBoard } from './useBoard'
import { KEPT_ENTRIES, useTimeline } from './useTimeline'

const ColonyDialogs = defineAsyncComponent(() => import('./ColonyDialogs.vue'))

/**
 * The familiars as a colony: each project a territory they stand about in,
 * who belongs to whom told by where they stand. What happened among them is
 * listed below and can be replayed.
 */
const { t, te } = useI18n()
const router = useRouter()
const describe = (failure: unknown) => describeConsoleError(failure, t, te)
const { board, loaded, error, load } = useBoard(() => t('power.home.unavailable'), describe)
const { asks: besides, load: loadBesides } = useBesideAsks(board)
// What is answered above a familiar's head: each apart, another can be answered meanwhile.
// The card is gone once its question is answered: that the sentence added to it was not taken is said above the colony.
const { answering, failed, answer: answerOne } = useAskAnswers(() => Promise.all([load(), loadBesides()]), lost => { said.value = lost })
const {
  entries, loading: timelineLoading, initialized: timelineInitialized, historicalThrough, error: timelineError, whole, dropped, base, wholeFits, fromBeginning,
} = useTimeline(() => null, describe)

// The entry what happened is replayed up to; null: as things stand now.
const position = ref<number | null>(null)
const successCues = useDeliveryCues(entries, () => timelineInitialized.value && !timelineLoading.value && position.value === null, () => historicalThrough.value)
const playing = ref(false)
const tidy = ref(0)
const holding = ref(false)
const links = ref<Record<string, string[]>>({})
const hostPositions = ref<Record<string, Spot>>({})
let layoutSaveTimer: ReturnType<typeof setTimeout> | null = null
let waitsTurn = 0
const asking = ref('')
const openedAsk = ref('')
const askSpace = ref({ top: 18, bottom: 18 })
watch(openedAsk, () => { askSpace.value = { top: 18, bottom: 18 } })
function reserveAskSpace(id: string, top: number, bottom: number) {
  if (id === openedAsk.value) askSpace.value = { top, bottom }
}
const parting = ref('')
const busy = ref('')
const actionError = ref('')
rememberAsks()
// What is said of an answer that was taken while the sentence added to it was not.
const said = ref('')
// Moves on every few seconds, so that what a familiar said a while ago leaves its head.
const clock = ref(Date.now() / 1000)
let ticking: ReturnType<typeof setInterval> | null = null
let stepping: ReturnType<typeof setInterval> | null = null
const STEP_MS = 700

const cards = computed<BoardCard[]>(() => [
  ...(board.value?.projects ?? []).filter(project => !project.archived).flatMap(project => project.members),
  ...(board.value?.loose ?? []),
  ...(board.value?.channels ?? []).map(item => item.card).filter((c): c is BoardCard => Boolean(c?.id)),
])
const byId = computed(() => new Map(cards.value.map(card => [card.id, card])))
const ghosts = computed(() => ghostsOf(entries.value, new Set(byId.value.keys())))
const ghostById = computed(() => new Map(ghosts.value.map(ghost => [ghost.id, ghost])))
const costumes = computed(() => new Map<string, Pick<BoardCard, 'id' | 'avatar' | 'preset' | 'preset_was' | 'parent'>>([
  ...cards.value.map(card => [card.id, card] as const),
  ...ghosts.value.map(ghost => [ghost.id, { ...ghost, avatar: ghost.preset }] as const),
]))
const seen = computed(() => firstSeen(entries.value, whole.value))
// From how they stood where the entries begin; once the first of those were let go, that is not where they begin.
const scene = computed(() => sceneAt(entries.value, position.value ?? entries.value.length - 1, dropped.value ? [] : base.value))

const nameOfCard = (card: BoardCard) => familiarName(card, t, te)
function nameOf(sessionId: string | null | undefined): string {
  if (!sessionId) return t('power.activity.someone')
  const card = byId.value.get(sessionId)
  if (card) return nameOfCard(card)
  return ghostById.value.get(sessionId)?.name || t('power.activity.someone')
}

function member(card: BoardCard): ColonyMember {
  const at = scene.value.get(card.id)
  const base = { id: card.id, name: nameOfCard(card), avatar: card.avatar, profession: originalProfession(card, costumes.value), leader: card.leader, parent: card.parent, team: card.team ?? null }
  if (position.value === null) {
    // As it stands now; what it said lately stays above it for a while.
    const fresh = at && clock.value - at.saidAt <= SAID_SECONDS ? at.said : ''
    const waits = card.commission?.status === 'waiting_user' ? card.commission : null
    return { ...base, look: familiarLook(card), successCue: successCues.value[card.id], said: fresh, hidden: false, ask: waits?.ask ?? null, commission: waits?.id ?? null }
  }
  // Replayed: as the entries up to the moment leave it. One that comes in later was not
  // there yet; one the entries never name stood by all along, and so does one from the
  // moment it comes in, whatever kind of entry names it first.
  if (at) return { ...base, look: at.look, said: at.said, hidden: false }
  return { ...base, look: 'idle', said: '', hidden: (seen.value.get(card.id) ?? -1) > position.value }
}

const lands = computed<Territory[]>(() => {
  const now = board.value
  if (!now) return []
  const made: Territory[] = (now.projects ?? [])
    .filter(project => !project.archived && project.members.length)
    .map(project => ({ key: `project:${project.name}`, name: project.name, loose: false, members: project.members.map(member) }))
  if (now.loose?.length) made.push({ key: 'loose', name: t('power.home.loose'), loose: true, members: now.loose.map(member) })
  const channelCards = (now.channels ?? []).map(item => item.card).filter((c): c is BoardCard => Boolean(c?.id))
  if (channelCards.length) {
    made.push({ key: 'channels', name: t('power.home.presets.messenger'), loose: true, members: channelCards.map(member) })
  }
  if (position.value === null) {
    // The one that would be opened for what waits for a busy one: drawn beside that one, not there yet.
    for (const item of besides.value) {
      const land = made.find(each => each.key === `project:${item.project}`)
      if (!land) continue
      const wanted = typeof item.ask.detail?.preset === 'string' ? item.ask.detail.preset : 'general'
      const avatar = item.leader ? 'boss' : wanted === 'shadow' ? 'shadow' : professionOf(wanted) ?? 'general'
      land.members.push({
        id: BESIDE_KEY + item.id,
        // The leader the project would get, or the one that would be opened beside a busy one.
        name: item.leader ? t('power.home.presets.boss') : item.member || t('power.home.states.unborn'),
        avatar, leader: item.leader,
        profession: professionOf(avatar) ?? sourceProfession(item.beside, costumes.value),
        parent: land.members.some(each => each.id === item.beside) ? item.beside : null, look: 'unborn', said: '', hidden: false,
      })
    }
    return made
  }
  // While what happened is replayed, those who took part and are gone since stand where they did.
  for (const ghost of ghosts.value) {
    const at = scene.value.get(ghost.id)
    if (!at) continue
    const key = ghost.project ? `project:${ghost.project}` : 'loose'
    let land = made.find(item => item.key === key)
    if (!land) {
      land = { key, name: ghost.project || t('power.home.loose'), loose: !ghost.project, members: [] }
      made.push(land)
    }
    land.members.push({
      id: ghost.id, name: ghost.name || t('power.activity.someone'), avatar: ghost.preset || 'worker',
      profession: ghost.preset === 'shadow'
        ? originalProfession({ id: ghost.id, avatar: 'shadow', preset: 'shadow', parent: ghost.parent }, costumes.value)
        : professionOf(ghost.preset) ?? 'general', leader: false,
      parent: ghost.parent, look: at.look, said: at.said, hidden: false,
    })
  }
  return made
})
const tally = computed(() => ({
  working: cards.value.filter(card => card.state === 'working').length,
  waiting: cards.value.filter(card => card.state === 'waiting_user').length + besides.value.length,
}))
const waiting = computed(() => cards.value.filter(card => card.state === 'waiting_user' && card.commission))
watch(waiting, cards => { if (openedAsk.value && !cards.some(card => card.id === openedAsk.value)) openedAsk.value = '' })
watch(asking, id => { if (id) openedAsk.value = '' })
/** What the user is answering: of a familiar that waits, or whether another is to be opened. Gone once it is not asked any more. */
const asked = computed<{ name: string; title: string; ask: BoardAsk | null; commission: string } | null>(() => {
  const card = waiting.value.find(each => each.id === asking.value)
  if (card?.commission) return { name: nameOfCard(card), title: card.commission.title, ask: card.commission.ask ?? null, commission: card.commission.id }
  const item = besides.value.find(each => BESIDE_KEY + each.id === asking.value)
  // What came is among what the question says: not said above it once more.
  return item ? { name: item.leader ? item.project : t('power.colony.besideTitle'), title: '', ask: item.ask, commission: item.id } : null
})
// The moment shown is an entry, kept by where it is among those held: when the oldest are let go to
// make room for new ones, it is that many places further to the front.
// Whether the moment that was shown went with them: said until another moment is asked for, since
// what is shown then is another entry, the oldest that is left.
const gone = ref(false)
watch(dropped, (now, before) => {
  if (position.value === null || now <= before) return
  const kept = position.value - (now - before)
  if (kept < 0) gone.value = true
  position.value = Math.max(0, kept)
})
/** Show the moment the user asks for (null: as things stand now). */
function show(index: number | null) {
  gone.value = false
  position.value = index
}
// Whether a dialog was ever asked for: they are loaded then, and stay.
const dialogs = ref(false)
watch([asking, parting], () => { if (asking.value || parting.value) dialogs.value = true })
// Why the last one was not taken is not said of the next.
watch([asking, parting], () => { actionError.value = '' })
const momentLabel = computed(() => {
  if (position.value === null) return t('power.colony.live')
  const entry = entries.value[position.value]
  return entry ? t('power.colony.at', { time: clockTime(entry.at, true) }) : ''
})

// The team whose list is shown below the colony, by its leader: the list is the leader's, and the team is told by the
// commission the leader is at, which changes. Gone with the leader, and not back with it.
const shownLeader = ref<string | null>(null)
const teamLeader = computed(() => (shownLeader.value ? byId.value.get(shownLeader.value) : undefined))
const shownTeamId = computed(() => teamLeader.value?.team ?? null)
watch(teamLeader, leader => { if (!leader) shownLeader.value = null })
const teamMembers = computed(() => cards.value.filter(card => card.parent === shownLeader.value))
// The commissions of the team's members: those every team formed for its commission named, and those of the ones on the board.
const teamMemberCommissions = computed(() => {
  const team = shownTeamId.value
  if (!team) return []
  const found = teamCommissions(entries.value, team)
  found.delete(team)
  for (const card of cards.value) if (card.team === team && !card.leader && card.commission?.id) found.add(card.commission.id)
  return [...found]
})
// The moment replayed, when one is: the list is as it stands now all the same, and says so.
const replayAt = computed(() => {
  const entry = position.value === null ? undefined : entries.value[position.value]
  return entry ? clockTime(entry.at, true) : null
})
function toggleTeam(_team: string, leader: string) {
  shownLeader.value = shownLeader.value === leader ? null : leader
}
/** The commission a leader is at now: its list is that commission's, and a team formed for another is over. */
const teamNow = (sessionId: string | null | undefined) => byId.value.get(sessionId ?? '')?.commission?.id ?? null

function open(land: Territory, id: string) {
  // The one that would be opened is no familiar yet: what is asked of it is answered.
  if (id.startsWith(BESIDE_KEY)) {
    asking.value = id
    return
  }
  // To what was said in it: its session, as the user asks for a familiar that is pressed.
  void router.push({ path: '/familiars/space', query: { project: land.loose ? undefined : land.name, familiar: id, view: 'talk' } })
}

/** Whom each familiar waits for is read when one is picked up: the lines are drawn only then. */
async function onHolding(held: boolean) {
  holding.value = held
  if (!held) return
  // Of two reads the one asked for last holds, whichever answers first.
  const mine = ++waitsTurn
  try {
    const made: Record<string, string[]> = {}
    for (const wait of (await getWaits()).waits) {
      const from = wait.waiter.session_id
      const to = wait.target.type === 'session' ? wait.target.session_id : null
      if (!from || !to) continue
      ;(made[from] ??= []).push(to)
      ;(made[to] ??= []).push(from)
    }
    if (mine === waitsTurn) links.value = made
  } catch {
    // Without them the lines to whom it started and who started it are drawn all the same.
    if (mine === waitsTurn) links.value = {}
  }
}

function stopPlaying() {
  if (stepping) clearInterval(stepping)
  stepping = null
  playing.value = false
}
function seek(index: number) {
  stopPlaying()
  show(Math.min(Math.max(0, index), Math.max(0, entries.value.length - 1)))
}
function toNow() {
  stopPlaying()
  show(null)
}
function togglePlay() {
  if (playing.value) return stopPlaying()
  if (!entries.value.length) return
  // From the beginning, unless a moment before the end is shown already.
  if (position.value === null || position.value >= entries.value.length - 1) show(0)
  playing.value = true
  stepping = setInterval(() => {
    const next = (position.value ?? 0) + 1
    if (next >= entries.value.length) return toNow()
    show(next)
  }, STEP_MS)
}

async function answer(given: GivenAnswer) {
  const now = asked.value
  // One answer to a question: nothing more is sent while one is on its way.
  if (!now || !saysSomething(given) || busy.value) return
  busy.value = answeringAs(given)
  actionError.value = ''
  said.value = ''
  try {
    said.value = await sendAnswer(now.commission, given, now.ask, t)
    asking.value = ''
  } catch (failure) {
    actionError.value = describeAnswerError(failure, t, te)
  }
  busy.value = ''
  await Promise.all([load(), loadBesides()])
}

/** Answer what a familiar asks from the card above its head. */
function answerAbove(id: string, given: GivenAnswer) {
  const commission = byId.value.get(id)?.commission
  // What was said of the last answer is not about this one.
  said.value = ''
  if (commission?.status === 'waiting_user') void answerOne({ id: commission.id, ask: commission.ask }, given)
}

/** Put the project away into the archive: its familiars leave the colony with it. */
async function part() {
  if (!parting.value) return
  busy.value = 'part'
  actionError.value = ''
  try {
    await archiveProject(parting.value)
    parting.value = ''
  } catch (failure) {
    actionError.value = describe(failure)
  }
  busy.value = ''
  await load()
}

interface TrackedHostEdit extends PendingHostEdit {
  local: boolean
  persisted: boolean
  confirmed?: boolean
}

let mounted = true
let hostLayoutLoading = false
const hostLayoutLoaded = ref(false)
const hostLayoutDirty = ref(false)
// Tracks uncommitted user edits (spot = moved, null = cleared by tidy) with per-edit tokens,
// persisted across page leaves until a host PUT carrying that exact edit token succeeds.
const pendingHostEdits = new Map<string, TrackedHostEdit>(
  Object.entries(readPendingHostEdits()).map(([id, edit]) => [id, { ...edit, local: false, persisted: true }]),
)

function mergePendingHostEditsToStorage(entries: Array<[string, TrackedHostEdit]>) {
  if (!entries.length) return
  const stored = readPendingHostEdits()
  for (const [id, edit] of entries) stored[id] = { spot: edit.spot, token: edit.token }
  if (writePendingHostEdits(stored)) {
    for (const [, edit] of entries) edit.persisted = true
  }
}

function reconcileRecoveredPendingEdits(): boolean {
  const stored = readPendingHostEdits()
  let dropped = false
  for (const [id, edit] of Array.from(pendingHostEdits.entries())) {
    if (edit.local) continue
    if (stored[id]?.token !== edit.token) {
      pendingHostEdits.delete(id)
      dropped = true
    }
  }
  return dropped
}

function parseHostPositions(raw: Record<string, ColonyLayoutPosition> | undefined | null): Record<string, Spot> {
  const parsed: Record<string, Spot> = {}
  for (const [id, pos] of Object.entries(raw ?? {})) {
    if (pos && typeof pos.x === 'number' && typeof pos.y === 'number' && Number.isFinite(pos.x) && Number.isFinite(pos.y)) {
      parsed[id] = { x: Math.min(1, Math.max(0, pos.x / 100)), y: Math.min(1, Math.max(0, pos.y / 100)) }
    }
  }
  return parsed
}

function flushHostLayoutSave(options: { silent?: boolean } = {}) {
  if (layoutSaveTimer) {
    clearTimeout(layoutSaveTimer)
    layoutSaveTimer = null
  }
  if (!hostLayoutLoaded.value) return
  try {
    if (typeof saveColonyLayout !== 'function') return
    reconcileRecoveredPendingEdits()
    const savedEdits = new Map(pendingHostEdits)
    if (!savedEdits.size) {
      hostLayoutDirty.value = false
      return
    }
    hostLayoutDirty.value = false
    // Serialize PUT calls through a tab-wide queue so earlier or unmounted deltas never overtake
    // newer drags from another mount, and revalidate tokens right before sending.
    void enqueueHostLayoutSave(async () => {
      const storedBefore = readPendingHostEdits()
      const activeEdits = new Map<string, TrackedHostEdit>()
      for (const [id, edit] of savedEdits.entries()) {
        if (edit.confirmed || (mounted && pendingHostEdits.get(id)?.token !== edit.token)) {
          continue
        }
        if (edit.persisted && storedBefore[id]?.token !== edit.token) {
          if (mounted && pendingHostEdits.get(id)?.token === edit.token) {
            pendingHostEdits.delete(id)
          }
          continue
        }
        activeEdits.set(id, edit)
      }
      if (!activeEdits.size) return
      // Send only changed IDs (with null deletion markers) using server-side merge so concurrent tabs
      // never overwrite each other's already-confirmed coordinates.
      const payload: Record<string, ColonyLayoutPosition | null> = {}
      for (const [id, edit] of activeEdits.entries()) {
        payload[id] = edit.spot === null
          ? null
          : { x: Math.round(edit.spot.x * 10000) / 100, y: Math.round(edit.spot.y * 10000) / 100 }
      }
      const res = await saveColonyLayout(payload, { merge: true })
      // Remove only entries whose exact edit token was confirmed by this PUT,
      // preventing ABA races (P -> Q -> P) and preserving other tabs' uncommitted edits.
      const storedAfter = readPendingHostEdits()
      let storedChanged = false
      for (const [id, sent] of activeEdits.entries()) {
        sent.confirmed = true
        if (mounted && pendingHostEdits.get(id)?.token === sent.token) {
          pendingHostEdits.delete(id)
        }
        if (storedAfter[id]?.token === sent.token) {
          delete storedAfter[id]
          storedChanged = true
        }
      }
      if (storedChanged) writePendingHostEdits(storedAfter)
      if (mounted && res?.positions && typeof res.positions === 'object') {
        const merged = parseHostPositions(res.positions)
        for (const [id, edit] of pendingHostEdits.entries()) {
          if (edit.spot === null) delete merged[id]
          else merged[id] = edit.spot
        }
        hostPositions.value = merged
      }
    }).catch((failure) => {
      if (!mounted) return
      hostLayoutDirty.value = true
      if (!options.silent) actionError.value = describe(failure)
    })
  } catch {
    // Ignore when layout API is unavailable.
  }
}

function scheduleHostLayoutSave() {
  if (!hostLayoutLoaded.value) return
  try {
    if (typeof saveColonyLayout !== 'function') return
  } catch {
    return
  }
  hostLayoutDirty.value = true
  if (layoutSaveTimer) clearTimeout(layoutSaveTimer)
  layoutSaveTimer = setTimeout(() => {
    flushHostLayoutSave()
  }, 400)
}

function onOnline() {
  if (!hostLayoutLoaded.value) {
    void loadHostLayout()
  } else if (hostLayoutDirty.value) {
    scheduleHostLayoutSave()
  }
}

async function loadHostLayout() {
  if (hostLayoutLoading || hostLayoutLoaded.value) return
  hostLayoutLoading = true
  try {
    if (typeof getColonyLayout !== 'function') return
    let res = await getColonyLayout()
    if (!mounted) return
    if (reconcileRecoveredPendingEdits()) {
      // Another tab confirmed or replaced a recovered edit while our GET was in flight;
      // refresh once so the UI reflects the post-confirmation server layout.
      try {
        const fresh = await getColonyLayout()
        if (!mounted) return
        if (fresh?.positions) res = fresh
      } catch {
        // Keep the initial response if the follow-up refresh fails.
      }
      reconcileRecoveredPendingEdits()
    }
    const parsed = parseHostPositions(res?.positions)
    const hadPending = pendingHostEdits.size > 0
    for (const [id, edit] of pendingHostEdits.entries()) {
      if (edit.spot === null) delete parsed[id]
      else parsed[id] = edit.spot
    }
    hostPositions.value = parsed
    hostLayoutLoaded.value = true
    if (hadPending) scheduleHostLayoutSave()
  } catch {
    // localStorage remains the fast local fallback when the host layout route is unavailable;
    // hostLayoutLoaded stays false so later drags will not overwrite persisted entries of other sessions.
  } finally {
    hostLayoutLoading = false
  }
}

function onLayoutChanged(
  _territory: string,
  spots: Record<string, Spot>,
  present: string[],
  cleared = false,
  changedIds?: string[],
) {
  const next: Record<string, Spot> = { ...hostPositions.value }
  const targetIds = changedIds ?? (cleared ? present : Object.keys(spots))
  const editedEntries: Array<[string, TrackedHostEdit]> = []
  if (cleared) {
    for (const id of present) {
      delete next[id]
      const edit: TrackedHostEdit = { spot: null, token: createPendingEditToken(), local: true, persisted: false }
      pendingHostEdits.set(id, edit)
      editedEntries.push([id, edit])
    }
  }
  for (const id of targetIds) {
    if (!present.includes(id)) continue
    const spot = spots[id]
    if (spot) {
      const copy = { x: spot.x, y: spot.y }
      next[id] = copy
      const edit: TrackedHostEdit = { spot: copy, token: createPendingEditToken(), local: true, persisted: false }
      pendingHostEdits.set(id, edit)
      editedEntries.push([id, edit])
    } else if (cleared) {
      delete next[id]
      const edit: TrackedHostEdit = { spot: null, token: createPendingEditToken(), local: true, persisted: false }
      pendingHostEdits.set(id, edit)
      editedEntries.push([id, edit])
    }
  }
  if (!editedEntries.length) return
  mergePendingHostEditsToStorage(editedEntries)
  hostPositions.value = next
  scheduleHostLayoutSave()
}

onMounted(() => {
  mounted = true
  ticking = setInterval(() => {
    clock.value = Date.now() / 1000
    if (!hostLayoutLoaded.value) {
      void loadHostLayout()
    } else if (hostLayoutDirty.value && !layoutSaveTimer) {
      flushHostLayoutSave({ silent: true })
    }
  }, 5000)
  window.addEventListener('online', onOnline)
  void loadHostLayout()
})
onBeforeUnmount(() => {
  mounted = false
  window.removeEventListener('online', onOnline)
  if (ticking) clearInterval(ticking)
  if (layoutSaveTimer || hostLayoutDirty.value) flushHostLayoutSave({ silent: true })
  stopPlaying()
})
defineExpose({ load })
</script>

<style scoped>
.colony, .notice, .waiting { display: flex; flex-direction: column; }
.colony { gap: 10px; min-height: 240px; }
.notice { align-items: center; gap: 6px; margin: 0; padding: 48px 20px; text-align: center; border: 1px dashed var(--nk-line); border-radius: var(--nk-r-card); color: var(--nk-ink-2); }
.notice--warn { padding: 14px 20px; border: 0; color: var(--nk-warn); }
.muted { margin: 0; color: var(--nk-ink-2); font-size: var(--nk-fs-xs); line-height: 1.6; }
.waiting { margin: 0; padding: 0; list-style: none; gap: 6px; }
.waiting li { display: flex; align-items: center; gap: 10px; padding: 8px 12px; border-radius: var(--nk-r-ctl); }
.who { flex: none; font-weight: 500; }
.what { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tools, .replay { display: flex; align-items: center; gap: 10px; }
.tally { display: flex; gap: 18px; color: var(--nk-ink-2); font-size: var(--nk-fs-sm); font-variant-numeric: tabular-nums; }
.tally .loud { color: var(--nk-warn); font-weight: 500; }
.grow { flex: 1; }
.field { display: flex; flex-wrap: wrap; justify-content: center; align-items: center; gap: 18px; padding: 18px 12px; overflow: hidden; }
.gate { position: fixed; z-index: 5; right: 32px; bottom: 28px; padding: 6px 12px; font-size: var(--nk-fs-xs); color: var(--nk-danger); border: 1.5px dashed var(--nk-danger); border-radius: var(--nk-r-ctl); background: var(--nk-surface-solid); opacity: 0; pointer-events: none; transition: opacity var(--nk-t-fast); }
.gate.on { opacity: 1; }
.replay input { flex: 1; min-width: 80px; appearance: none; accent-color: var(--nk-primary); height: 6px; border-radius: var(--nk-r-pill); background: var(--nk-groove); cursor: pointer; }
.replay input:disabled { opacity: .45; cursor: not-allowed; }
.replay input::-webkit-slider-thumb { appearance: none; width: 14px; height: 14px; border-radius: 50%; background: var(--nk-knob); border: 2px solid var(--nk-primary); box-shadow: var(--nk-lit-glow); }
.replay input:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; }
.moment { flex: none; min-width: 70px; font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; }
.feed-title { margin: 6px 0 0; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
</style>
