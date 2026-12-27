<template>
  <section class="colony" data-testid="familiar-colony">
    <p v-if="said" class="notice notice--warn" role="status" data-testid="colony-ask-notice">{{ said }}</p>
    <p v-if="error" class="notice notice--warn" role="status" data-testid="board-error">{{ error }}</p>
    <!-- Whether another is to be opened for a project the board does not show yet: answered from here meanwhile. -->
    <p v-for="item in besidesUndrawn" :key="item.id" class="notice notice--warn" :data-beside="item.id">
      {{ item.leader ? item.project : t('power.colony.besideWho', { name: nameOf(item.beside) }) }} · {{ askSummary(item.ask, t, te) }}
      <el-button size="small" type="primary" plain @click="asking = BESIDE_KEY + item.id">{{ t('power.colony.answer') }}</el-button>
    </p>

    <ColonyCanvas
      v-if="lands.length || gateOpen"
      :lands="lands" :ask-id="askId" :answering="answering" :failed="failed" :replaying="position !== null" :links="links"
      :opened-team="shownTeamId" :success-enabled="position === null" :parting="atGate"
      @open="open" @open-land="openLand" @ask="asking = $event" @pick-ask="pickedAsk = $event" @answer="answerAbove"
      @team="toggleTeam" @holding="onHolding" @part="parting = atGate = $event" @gate="gateOpen = $event"
    />
    <!-- Nobody there: one asleep, and a word on how they come. -->
    <div v-else-if="loaded && !error" class="empty" data-testid="board-empty">
      <span class="empty__cat" aria-hidden="true">
        <FamiliarAvatar v-if="sleeperArt" avatar="general" look="asleep" :leader="false" :size="96" />
        <FamiliarPlaceholder v-else avatar="general" look="asleep" :leader="false" :size="96" />
      </span>
      <strong>{{ t('power.home.empty') }}</strong>
      <span class="muted">{{ t('power.home.emptyHint') }}</span>
    </div>

    <!-- What happened last, a line or two; how the familiars are shown beside it. -->
    <div class="recent" data-testid="colony-recent">
      <span class="recent__label">{{ t('power.colony.recent') }}</span>
      <p class="recent__text">
        <span v-for="(line, index) in recent" :key="index" class="recent__item" :class="{ 'recent__item--older': index > 0 }">{{ line }}</span>
      </p>
      <button v-if="entries.length" type="button" class="recent__all" data-testid="colony-recent-all" @click="toFeed">{{ t('power.colony.allActivity') }}</button>
      <slot name="trail" />
    </div>

    <!-- Below the colony, where a team's list was asked for: the list it shares, as it stands now. -->
    <Transition name="team-tasks">
      <TeamTaskPanel
        v-if="teamLeader"
        :leader="teamLeader" :members="teamMembers" :member-commissions="teamMemberCommissions" :title="nameOfCard(teamLeader)" :replay-at="replayAt"
        @close="shownLeader = null"
      />
    </Transition>

    <!-- What happened can be looked at with nobody left as well: those who took part come back while it is replayed. -->
    <!-- Said with nobody there and nothing read as well: nothing to replay is not the same as nothing that could be read. -->
    <p v-if="timelineError" class="muted" role="status" data-testid="timeline-error">{{ timelineError }}</p>
    <template v-if="lands.length || entries.length">
      <div class="replay" data-testid="colony-replay">
        <el-button size="small" :disabled="!entries.length" data-testid="replay-play" @click="togglePlay">
          <NekoIcon :icon="playing ? iconMediaPause : iconMediaPlay" /><span class="nk-capbox">{{ playing ? t('power.colony.pause') : t('power.colony.replay') }}</span>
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

      <h2 ref="feedTitle" class="feed-title" tabindex="-1">{{ t('power.activity.title') }}</h2>
      <ActivityFeed :entries="entries" :current="position" :name-of="nameOf" :team-now="teamNow" :loading="timelineLoading" @pick="seek" />
    </template>

    <!-- Loaded when first needed: what a dialog is drawn with is not part of the first page. -->
    <ColonyDialogs
      v-if="dialogs"
      :asking="asked" :parting="parting" :busy="busy" :error="actionError"
      @answer="answer" @part="part" @close-ask="asking = ''" @close-part="keepIt"
    />
  </section>
</template>

<script lang="ts">
/** How many times the page was set up: the newest one says the line beside the page's title. */
let headTurns = 0
/** The first screen is long drawn: an empty colony's sleeper is drawn by its artwork at once from then on. */
let firstScreenPast = false
</script>

<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch, watchEffect } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { isInAgency, openAgency } from '@/utils/openAgency'
import { iconMediaPause, iconMediaPlay } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { archiveProject, getWaits } from '@/api/console'
import type { BoardAsk, BoardCard } from '@/api/console'
import { useConsoleHead } from '@/components/layout/consoleNav'
import { answeringAs, askSummary, describeAnswerError, rememberAsks, saysSomething } from '../ask'
import type { GivenAnswer } from '../ask'
import { sendAnswer, useAskAnswers } from '../useAskAnswers'
import { describeConsoleError, familiarLook, familiarName } from '../powerFormat'
import ActivityFeed from './ActivityFeed.vue'
import { SAID_SECONDS, clockTime, describeEntry, firstSeen, ghostsOf, sceneAt, toldInFeed } from './activity'
import { useDeliveryCues } from './useDeliveryCues'
import FamiliarPlaceholder from './figure/FamiliarPlaceholder.vue'
import { originalProfession, professionOf, sourceProfession } from './figure/familiarIdentity'
import ColonyCanvas from './ColonyCanvas.vue'
import FamiliarAvatar from './FamiliarAvatar.vue'
import { narrate } from './canvas/narrate'
import { moodOf } from './members'
import type { ColonyMember, Territory } from './members'
import { BESIDE_KEY, useBesideAsks } from './useBesideAsks'
import { TeamTaskPanel } from './teamLazy'
import { teamCommissions } from './teamScope'
import { useBoard } from './useBoard'
import { KEPT_ENTRIES, useTimeline } from './useTimeline'

const ColonyDialogs = defineAsyncComponent(() => import('./ColonyDialogs.vue').catch((failure: unknown) => {
  // Without the dialog nothing can be said yes or no to: whoever is in the gate comes out again. It is tried anew the next
  // time one is needed (one that failed to load stays failed for as long as it is mounted).
  parting.value = atGate.value = asking.value = ''
  dialogs.value = false
  throw failure
}))

/**
 * The familiars as a colony: each project a group on a pad of its own (`ColonyCanvas.vue`), who
 * belongs to whom told by where they stand. What one asks is answered beside it; what happened
 * among them is said below, listed in full further down, and can be replayed. The line beside
 * the page's title says where things stand.
 */
/** `asking`: whether a question is shown on the canvas (its "allow" is then the one lit button). */
const emit = defineEmits<{ asking: [on: boolean] }>()
const { t, te } = useI18n()
const router = useRouter()
const describe = (failure: unknown) => describeConsoleError(failure, t, te)
const { board, loaded, error, load } = useBoard(() => t('power.home.unavailable'), describe)
const { asks: besides, load: loadBesides } = useBesideAsks(board)
// What is answered beside a familiar: each apart, another can be answered meanwhile.
// The card is gone once its question is answered: that the sentence added to it was not taken is said above the colony.
const { answering, failed, answer: answerOne } = useAskAnswers(() => Promise.all([load(), loadBesides()]), lost => { said.value = lost })
const {
  entries, loading: timelineLoading, initialized: timelineInitialized, historicalThrough, error: timelineError, whole, dropped, base, wholeFits, fromBeginning,
} = useTimeline(() => null, describe)

// The entry what happened is replayed up to; null: as things stand now.
const position = ref<number | null>(null)
const successCues = useDeliveryCues(entries, () => timelineInitialized.value && !timelineLoading.value && position.value === null, () => historicalThrough.value)
const playing = ref(false)
const links = ref<Record<string, string[]>>({})
let waitsTurn = 0
const asking = ref('')
// The question the user chose to look at; the earliest that waits otherwise.
const pickedAsk = ref('')
const parting = ref('')
// The project one of whose familiars is in the gate: from being dropped there until the user says no, or it was put away.
const atGate = ref('')
// Somebody is still on the way through the gate: the last project's familiars, too, are seen to go before the canvas does.
const gateOpen = ref(false)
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
  const base = {
    id: card.id, name: nameOfCard(card), avatar: card.avatar, profession: originalProfession(card, costumes.value), leader: card.leader,
    parent: card.parent, team: card.team ?? null,
  }
  if (position.value === null) {
    // As it stands now; what it said lately stays above it for a while.
    const fresh = at && clock.value - at.saidAt <= SAID_SECONDS ? at.said : ''
    const waits = card.commission?.status === 'waiting_user' ? card.commission : null
    // What it is at now: only as things stand now, not at a moment replayed.
    return { ...base, doing: card.doing, look: familiarLook(card), successCue: successCues.value[card.id], said: fresh, hidden: false, ask: waits?.ask ?? null, commission: waits?.id ?? null }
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
const waiting = computed(() => cards.value.filter(card => card.state === 'waiting_user' && card.commission))
/** Of those whether another is to be opened, the ones whose project the colony does not draw (yet): no familiar of theirs to press. */
const besidesUndrawn = computed(() => (position.value === null
  ? besides.value.filter(item => !lands.value.some(land => land.key === `project:${item.project}`))
  : []))
/**
 * Whose question the bubble shows: the one the user picked while it still waits, or else the first that waits in
 * the board's order (the board says nothing of when each asked). None while replaying.
 */
const askId = computed(() => {
  if (position.value !== null) return null
  const asks = waiting.value.filter(card => card.commission?.ask)
  return (asks.find(card => card.id === pickedAsk.value) ?? asks[0])?.id ?? null
})
watch(waiting, list => { if (pickedAsk.value && !list.some(card => card.id === pickedAsk.value)) pickedAsk.value = '' })
watch(askId, id => emit('asking', !!id), { immediate: true })
/** What the user is answering in full: of a familiar that waits, or whether another is to be opened. Gone once it is not asked any more. */
const asked = computed<{ name: string; title: string; ask: BoardAsk; commission: string } | null>(() => {
  // A familiar that waits with no question is answered in its talk (its mark opens that), not here.
  const card = waiting.value.find(each => each.id === asking.value)
  if (card?.commission?.ask) return { name: nameOfCard(card), title: card.commission.title, ask: card.commission.ask, commission: card.commission.id }
  const item = besides.value.find(each => BESIDE_KEY + each.id === asking.value)
  // What came is among what the question says: not said above it once more.
  return item ? { name: item.leader ? item.project : t('power.colony.besideTitle'), title: '', ask: item.ask, commission: item.id } : null
})

// The line beside the page's title, as things stand now.
const head = useConsoleHead()
const stateWord = (look: string) => (te(`power.home.states.${look}`) ? t(`power.home.states.${look}`) : look)
const status = computed(() => {
  if (!loaded.value || error.value) return null
  const live = cards.value.map(card => ({ card, look: familiarLook(card) }))
  const waits = [
    ...live.filter(({ look }) => moodOf(look) === 'waiting').map(({ card }) => nameOfCard(card)),
    // Whether another is to be opened (or a leader given): the project waits for that word.
    ...besides.value.map(item => item.project),
  ]
  const only = live.length === 1 && !besides.value.length ? live[0]! : null
  return narrate({
    waiting: waits,
    busy: live.filter(({ look }) => moodOf(look) === 'busy').length,
    idle: live.filter(({ look }) => moodOf(look) === 'idle').length,
    sleeping: live.filter(({ look }) => moodOf(look) === 'sleeping').length,
    total: live.length + besides.value.length,
    only: only ? { name: nameOfCard(only.card), doing: only.card.doing || stateWord(only.look) } : null,
  }, t) || null
})
// Written by the newest of this page only: while switching tabs the one leaving neither writes nor clears it.
const headTurn = ++headTurns
watchEffect(() => { if (head && headTurn === headTurns) head.status.value = status.value })

// What happened last, newest first.
const recent = computed(() => entries.value.filter(toldInFeed).slice(-2).reverse().map(entry => describeEntry(entry, nameOf, t, te)))
const feedTitle = ref<HTMLElement | null>(null)
function toFeed() {
  feedTitle.value?.scrollIntoView({ behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' })
  feedTitle.value?.focus({ preventScroll: true })
}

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

function open(landKey: string, id: string) {
  // The one that would be opened is no familiar yet: what is asked of it is answered.
  if (id.startsWith(BESIDE_KEY)) {
    asking.value = id
    return
  }
  // To what was said in it: the agency has the conversations, but for those of whom it has none (looked back at, some are on no board any more).
  if (isInAgency(byId.value.get(id))) return openAgency(id)
  const land = lands.value.find(each => each.key === landKey)
  void router.push({ path: '/familiars/space', query: { project: land && !land.loose ? land.name : undefined, familiar: id } })
}
/** A project's name was pressed: the project in the familiar space. */
function openLand(landKey: string) {
  const land = lands.value.find(each => each.key === landKey)
  if (land && !land.loose) void router.push({ path: '/familiars/space', query: { project: land.name } })
}

/** Whom each familiar waits for is read when one is picked up: the lines are drawn only then. */
async function onHolding(held: boolean) {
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

/** Answer what a familiar asks from the bubble beside it. */
function answerAbove(id: string, given: GivenAnswer) {
  const commission = byId.value.get(id)?.commission
  // What was said of the last answer is not about this one.
  said.value = ''
  if (commission?.status === 'waiting_user') void answerOne({ id: commission.id, ask: commission.ask }, given)
}

/**
 * The dialog was closed. It says so of itself as well, once it has faded out after a yes: then it is not a no. Nor is it one
 * while the yes is on its way: closing takes nothing back, and the familiar stays in the gate until it is known what came of it.
 */
function keepIt() {
  if (!parting.value) return
  if (onItsWay !== parting.value) atGate.value = ''
  parting.value = ''
}
/** The project whose putting away was asked for and not answered yet. */
let onItsWay = ''

/** Put the project away into the archive: its familiars leave the colony with it. */
async function part() {
  const project = parting.value
  // Once is enough: an answer given to another meanwhile leaves the button free to be pressed again.
  if (!project || onItsWay === project) return
  busy.value = 'part'
  onItsWay = project
  // Why another try was not taken is not said of this one.
  actionError.value = said.value = ''
  let away = false
  try {
    await archiveProject(project)
    away = true
  } catch (failure) {
    // Said in the dialog, or above the colony where that was closed meanwhile: then the familiar comes out as well.
    if (parting.value === project) actionError.value = describe(failure)
    else {
      said.value = describe(failure)
      if (atGate.value === project) atGate.value = ''
    }
  }
  onItsWay = ''
  busy.value = ''
  if (away) {
    // Put away: it goes at once, however long the board takes to be read again, and the gate is free for the next.
    // (With no revision: what it is read as next is taken whole, also where the same project came back meanwhile.)
    // One of it being answered in full stays until then: what is written there goes with it, and it may be there again.
    const now = board.value
    const written = now?.projects?.some(each => each.name === project && each.members.some(card => card.id === asking.value))
    if (now) board.value = { ...now, revision: '', projects: written ? now.projects : now.projects?.filter(each => each.name !== project) }
    if (parting.value === project) parting.value = ''
    await nextTick()
    if (atGate.value === project) atGate.value = ''
  }
  await load()
}

// With nobody there, the sleeper is drawn by its plain stand-in at first: the familiars' artwork (~96 KB) is not
// part of the first screen of a colony that shows no other familiar.
const SLEEPER_ART_AFTER_MS = 1200
const sleeperArt = ref(firstScreenPast)
let sleeperTimer: ReturnType<typeof setTimeout> | null = null

onMounted(() => {
  ticking = setInterval(() => { clock.value = Date.now() / 1000 }, 5000)
  if (!firstScreenPast) sleeperTimer = setTimeout(() => { sleeperArt.value = firstScreenPast = true }, SLEEPER_ART_AFTER_MS)
})
onBeforeUnmount(() => {
  if (ticking) clearInterval(ticking)
  if (sleeperTimer) clearTimeout(sleeperTimer)
  stopPlaying()
  if (head && headTurn === headTurns) head.status.value = null
  emit('asking', false)
})
defineExpose({ load })
</script>

<style scoped>
.colony { display: flex; flex-direction: column; gap: 10px; min-height: 240px; }
.notice { margin: 0; padding: 10px 14px; border-radius: var(--nk-r-ctl); color: var(--nk-ink-2); }
.notice--warn { color: var(--nk-warn); }
.muted { margin: 0; color: var(--nk-ink-2); font-size: var(--nk-fs-xs); line-height: 1.6; }
.empty {
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; min-height: 320px; padding: 32px 20px;
  border-radius: var(--nk-r-panel); background: color-mix(in srgb, var(--nk-sky-a) 30%, transparent); color: var(--nk-ink-2); text-align: center;
}
.empty strong { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.empty__cat { display: block; width: 96px; height: 96px; }
.recent { display: flex; align-items: center; gap: var(--nk-s-3); min-height: 40px; padding: var(--nk-s-1) var(--nk-s-2) 0; }
.recent__label { flex: none; color: var(--nk-ink-3); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.recent__text { flex: 1; min-width: 0; margin: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; color: var(--nk-ink); font-size: var(--nk-fs-md); letter-spacing: var(--nk-track); }
.recent__item--older { color: var(--nk-ink-2); }
.recent__item + .recent__item::before { content: "·"; margin: 0 var(--nk-s-2); color: var(--nk-ink-3); }
.recent__all {
  flex: none; padding: 2px 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink);
  font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track);
}
.recent__all:hover { text-decoration: underline; }
.recent__all:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: 2px; border-radius: var(--nk-r-row); }
.replay { display: flex; align-items: center; gap: 10px; }
.replay input { flex: 1; min-width: 80px; appearance: none; accent-color: var(--nk-primary); height: 6px; border-radius: var(--nk-r-pill); background: var(--nk-groove); cursor: pointer; }
.replay input:disabled { opacity: .45; cursor: not-allowed; }
.replay input::-webkit-slider-thumb { appearance: none; width: 14px; height: 14px; border-radius: 50%; background: var(--nk-knob); border: 2px solid var(--nk-primary); box-shadow: var(--nk-lit-glow); }
.replay input:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; }
.moment { flex: none; min-width: 70px; font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; }
.feed-title { margin: 6px 0 0; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); outline: none; }
</style>
