<template>
  <!-- The conversation and, beside it, what came of the work: `data-overview` is `off` where there is nothing to show or it
       was put away, `side` on a wide window, `over` where it lies over the talk. -->
  <div class="session" :class="{ 'is-dragging': dragging }" :data-overview="place" :style="{ '--overview-w': panel ? PANEL_W : `${overview.width.value}px`, '--dock-h': `${dockHeight}px` }" data-testid="agency-session">
    <div class="session__talk">
      <p v-if="theirs && !shown" class="session__gone" role="status" data-testid="outside-reading">
        <template v-if="unread"><span>{{ t('outside.talk.unread', { why: whyOf(unread) }) }}</span><button type="button" class="nk-btn nk-btn--secondary nk-btn--sm" @click="read"><span>{{ t('outside.talk.again') }}</span></button></template>
        <template v-else><i class="nk-star" />{{ t('outside.talk.reading', { kind: kindName }) }}</template>
      </p>
      <TalkStream v-else-if="journal && row" :key="store.again" ref="talk" :journal="journal" :row="row" :taking="taking" @back="back" @waiting="backWaiting" @again-said="sayAgain" />
      <p v-else-if="absent" class="session__gone">{{ absent }}</p>
      <div v-else />
      <div v-if="row" ref="dock" class="session__dock">
        <div class="session__col">
          <div v-if="aside" class="aside nk-surface-enter" role="status" data-testid="aside">
            <p class="aside__asked">{{ aside.question }}</p>
            <p v-if="aside.state === 'asking'" class="aside__wait"><i class="nk-star" />{{ t('composer.asking') }}</p>
            <p v-else-if="aside.state === 'failed'" class="aside__bad">{{ aside.failure ? describe(aside.failure) : t('composer.asideFailed') }}</p>
            <ProseText v-else :text="aside.answer" class="aside__said" />
            <button type="button" class="nk-winbtn aside__x" :aria-label="t('composer.letGo')" @click="store.aside = null"><NekoIcon :icon="iconX" :size="14" /></button>
          </div>
          <!-- One line at a time stands here: what went wrong comes before what is only asked. -->
          <NoticeLine v-if="mayAsk && !wrong && !quotaSaid && !question && !elsewhere" />
          <QuotaNote v-if="quotaSaid && !wrong && !question && !elsewhere && !shut && !row.archived" :said="quotaSaid" @seen="quotaSeen" @another="router.push({ name: 'AgencySummon', query: { kind: row.runtime } })" />
          <HeedLine v-if="wrong" :said="wrong" :bad="!onlyKept" :closes="busy || !hold.unstopped" @close="letGo()" />
          <div ref="shell" class="session__shell">
            <AskCard v-if="question" :key="commission" :row="row" :ask="question" :commission="commission" :quiet="quiet" :stopping="hold.stopping" :answer="answer" @stop="stop" />
            <p v-else-if="elsewhere" class="session__elsewhere" role="status" data-testid="ask-elsewhere">{{ elsewhere }}</p>
            <p v-else-if="shut" class="session__elsewhere" role="status" data-testid="outside-shut">{{ shut }}</p>
            <div v-else-if="row.archived" class="session__elsewhere" data-testid="archived-note">
              <span>{{ t('composer.archived') }}</span>
              <button type="button" class="nk-btn nk-btn--secondary nk-btn--sm" :disabled="recalling" @click="recall"><span>{{ t('composer.recall') }}</span></button>
            </div>
            <!-- Kept while a question stands in its place: what was typed stays typed. -->
            <ComposerBox
              v-show="!question && !elsewhere && !row.archived && !shut" ref="composer" v-model="draft" :name="row.name" :busy="busy" :abilities="abilities" :stoppable="stoppable" :stopping="hold.stopping" :hint="theirs ? t('outside.talk.placeholder', { kind: kindName }) : undefined"
              @send="send" @stop="stop" @typed="typedAt = Date.now()"
            />
          </div>
          <p v-if="(question || elsewhere) && draft.trim()" class="session__draft" data-testid="draft-kept"><NekoIcon :icon="iconEdit" :size="14" /><span>{{ t('composer.kept') }}<em>{{ t('composer.quoted', { text: draft.trim() }) }}</em></span></p>
          <UnderBar v-else-if="!question && !elsewhere" :row="row" :abilities="abilities">
            <SmallNumbers :session="session" :meter="meter" @usage="toUsage" />
          </UnderBar>
          <div v-else class="session__under" />
        </div>
      </div>
    </div>
    <Transition name="overview">
      <div v-if="row && place !== 'off'" class="session__overview">
        <!-- Its edge can be moved, as that of the list on the left. -->
        <div
          v-if="place === 'side' && !panel" class="session__edge" role="separator" aria-orientation="vertical" tabindex="0" :aria-label="t('board.overview.resize')"
          :aria-valuenow="overview.width.value" :aria-valuemin="OVERVIEW.narrowest" :aria-valuemax="OVERVIEW.widest"
          @pointerdown="grab" @keydown.left.prevent="overview.setWidth(overview.width.value + 12)" @keydown.right.prevent="overview.setWidth(overview.width.value - 12)" @dblclick="overview.setWidth(OVERVIEW.usual)"
        />
        <OverviewBar ref="bar" v-model:panel="panel" :row="row" :task="task" :meter="meter" :fresh="fresh" :viewed="viewed" @go="go" @usage="toUsage" @leave="overview.leave" @show="show" @view="view" />
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, provide, ref, shallowReactive, shallowRef, watch, watchEffect } from 'vue'
import { useElementSize } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { iconEdit, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { answerCommission, consoleErrorCode, recallFamiliar, stopCommission, whatBecameOf } from '@/api/console'
import type { Settled } from '@/api/console'
import { refused } from './refused'
import { randomId } from '@/utils/randomId'
import type { BoardAsk } from '@/api/console'
import { answerBody, describeAnswerError } from '@/components/power/ask'
import type { GivenAnswer } from '@/components/power/ask'
import { useMeter } from './board/meter'
import { OVERVIEW, PANEL, looked, opened, useOverview } from './board/overview'
import OverviewBar from './board/OverviewBar.vue'
import SmallNumbers from './board/SmallNumbers.vue'
import { useMade } from './board/made'
import { readTask, taskOf } from './board/task'
import type { Place } from './board/task'
import AskCard from './components/AskCard.vue'
import ComposerBox from './components/ComposerBox.vue'
import ProseText from './components/ProseText'
import HeedLine from './components/HeedLine.vue'
import QuotaNote from './components/QuotaNote.vue'
import TalkStream from './components/TalkStream.vue'
import UnderBar from './components/UnderBar.vue'
import { glideOf } from './glide'
import type { BriefEntry } from './journal/types'
import type { Glide } from './glide'
import { SESSION, VIEW } from './here'
import type { Viewed } from './here'
import { kindOf } from './kinds'
import { sessionOf, useOutsideStore } from './outside/store'
import type { Refusal } from './outside/store'
import { useQuotaNote } from './quotaNote'
import NoticeLine from './sessions/NoticeLine.vue'
import { useNoticeChoice } from './sessions/notice'
import { useRefusals } from './refusals'
import { IN_HAND, useAgencyStore } from './store'
import type { Say } from './store'
import { useWords } from './words'

/** One familiar's conversation, and below it the place where the user talks to it, or answers it. */
const words = useWords()
const { t, has } = words
const { t: tt, te } = useI18n()
const store = useAgencyStore()
const router = useRouter()
// The one it was opened with: while it fades out, the next one's is in the store already.
const first = store.journal
const session = first?.session ?? ''
/** Written anew by its own program while it is shown, it is another one. */
const journal = computed(() => (store.journal?.session === session ? store.journal : first))
provide(SESSION, session)

// -- one of another program, also once the user said something to it here -----------------------------
const others = useOutsideStore()
const mine = computed(() => store.rowOf(session))
const theirs = computed(() => (!mine.value || mine.value.outside ? others.rowOf(session) : null))
const kindName = computed(() => kindOf(theirs.value?.runtime ?? '').full ?? '')
/** Something of it can be shown: what was read before, at least, while its program is asked; of one that is among the familiars there is something. */
const wasRead = ref(false)
const shown = computed(() => wasRead.value || Boolean(mine.value) || Boolean(journal.value?.turns.value.length)
  // What the user said here and could not be sent is wanted back, whether or not anything of it could be read.
  || store.sent.some((item) => item.session === session && item.state !== 'back'))
const unread = computed(() => others.unread.get(session) ?? null)
const whyOf = ({ code, detail }: Refusal) => [t(has(`outside.why.${code}`) ? `outside.why.${code}` : 'outside.why.failed'), detail].filter(Boolean).join('：')
async function read() {
  const went = await others.open(session)
  // What was read of it before is there also where its program does not answer now.
  await store.readOn(session)
  wasRead.value = went || Boolean(journal.value?.turns.value.length)
}
/** Nothing can be said in it. What is in hand in it is seen through all the same: it can be stopped, and told more. */
const shut = computed(() => (!theirs.value || stoppable.value ? '' : theirs.value.only_read ? t('outside.talk.onlyRead') : theirs.value.missing ? t('outside.talk.gone', { kind: kindName.value }) : ''))
watch(() => Boolean(theirs.value || mine.value?.outside), (is) => { if (is) void read() }, { immediate: true })

const row = computed(() => mine.value ?? (theirs.value ? sessionOf(theirs.value, t('outside.untitled')) : null))
const describe = useRefusals()
// Not among those at work: it may have been put away. Only when it is not there either is it gone.
const missing = computed(() => store.loaded && !store.failure && !row.value)
const sought = ref(false)
watch(missing, async (now) => {
  sought.value = false
  if (!now) return
  if (await others.seek(session)) return
  await store.loadArchived()
  sought.value = true
}, { immediate: true })
const unlisted = computed(() => store.failure ?? store.shelfFailure)
const absent = computed(() => (row.value ? '' : unlisted.value ? describe(unlisted.value) : missing.value && sought.value ? t('turn.gone') : ''))
const abilities = computed(() => store.abilitiesOf(row.value?.runtime ?? 'builtin'))
const busy = computed(() => IN_HAND.has(row.value?.commission?.status ?? ''))
const commission = computed(() => row.value?.commission?.id ?? '')
const draft = computed({ get: () => store.drafts[session] ?? '', set: (text) => { store.drafts[session] = text } })
const aside = computed(() => (store.aside?.session === session ? store.aside : null))
const said = ref('')
/** All there is to say is that something is heard as it would have been: nothing went wrong with that. */
const kept = ref(false)
/** What a stop would be of, and which run of it: the same one as long as that is the same. */
const toStop = computed<{ id: string; run: number | null }>((was) => {
  const id = busy.value || row.value?.commission?.status === 'cancelled' ? commission.value : ''
  const run = (id && row.value?.commission?.run) || null
  return was?.id === id && was.run === run ? was : { id, run }
})
/**
 * What is known of stopping what is in hand. Another one with each thing taken in hand, the same commission taken up again
 * included (another run), also when it only made room for another: a reply that comes late goes where it was asked for, and says nothing of
 * what the button stops by then. At rest it is in hand still: what was to be stopped, and was not, wakes up again. Put down as
 * stopped, which is for good, it is the same one too: the host writes that first and closes what works on it afterwards. Where
 * that failed it is said, before or after the row has changed, and it can be stopped once more: the host closes what is left.
 */
const hold = computed(() => shallowReactive({ commission: toStop.value.id, run: toStop.value.run, stopping: false, unstopped: '', tries: 0 }))
const stoppable = computed(() => busy.value || hold.value.stopping || Boolean(hold.value.unstopped))
/** What was to be taken back, and nobody can say yet whether it was: said for as long as that is so, also where the page was left meanwhile. */
const unsure = computed(() => store.unsureOf(session))
const wrong = computed(() => [said.value, hold.value.unstopped, unsure.value ? describe(unsure.value) : ''].filter(Boolean).join(' '))
const onlyKept = computed(() => kept.value && !hold.value.unstopped && !unsure.value)
/**
 * Something else is done: what went wrong before that is over. Not that something put down as stopped is still open, which
 * nothing but this keeps the button for: until it is stopped, or something else is in hand.
 */
function letGo(of = hold.value) {
  said.value = ''
  kept.value = false
  store.hush(session)
  if (busy.value) of.unstopped = ''
}

// -- a question takes the place of the input -------------------------------------------------------
const TYPED_LATELY_MS = 1500
const DEAF_MS = 600
const ELSEWHERE_MS = 2000
const composer = ref<InstanceType<typeof ComposerBox> | null>(null)
const shell = ref<HTMLElement | null>(null)
const typedAt = ref(0)
const quiet = ref(0)
/** Answered in this window: its card does not come back while the list still has it. */
const given = ref('')
/** On its way from here: gone meanwhile, it was not answered elsewhere. */
const answering = ref('')
const asked = computed<BoardAsk | null>(() => (row.value?.state === 'waiting_user' ? row.value.ask : null))
const question = computed(() => (asked.value && (!asked.value.id || asked.value.id !== given.value) ? asked.value : null))
const elsewhere = ref('')
let clearing: ReturnType<typeof setTimeout> | null = null

/** The question that was answered last from here; and each time that was, of which nothing is known yet. */
let last = ''
const tries = new Set<string>()
async function answer(what: GivenAnswer, andStop: boolean) {
  const ask = question.value
  const of = commission.value
  const held = hold.value
  if (!ask) return
  const mine = ask.id ?? ''
  const request = randomId()
  if (last !== mine) tries.clear()
  last = mine
  tries.add(request)
  /** Whether the host is asked on about it. */
  let asked = false
  const { tries: stops } = held
  answering.value = mine
  // Its reply may come late, when the next question was answered as well: then nothing is said of this one any more.
  const latest = () => last === mine
  /** Nothing came of this time. It may still of another. */
  const letOff = () => {
    tries.delete(request)
    if (latest() && !tries.size) answering.value = ''
  }
  const taken = (done?: Pick<Settled, 'note_taken' | 'stopped' | 'status' | 'code'>) => {
    tries.delete(request)
    if (!latest()) return
    answering.value = mine
    // It was to be stopped by itself since: how that went is what counts.
    const since = held.tries === stops ? null : held.unstopped
    letGo(held)
    if (done?.note_taken === false) said.value = tt('power.ask.noteLost')
    // One that came to its end by itself with the answer was not stopped either: there is nothing left to stop.
    if (since !== null) held.unstopped = since
    else if (andStop && !done?.stopped && !(done?.status && !done.code)) held.unstopped = t('ask.notStopped')
    given.value = mine
  }
  try {
    // To stop it as well is one thing with the answer: the host knows which run it was that asked.
    taken(await answerCommission(of, { ...answerBody(what, ask), ...(andStop && { then_stop: true }), request }).catch(async (failure) => {
      // No reply is no refusal: the host may have it, and says so when it is asked, and whether it was stopped.
      const settled = refused(failure) ? null : await whatBecameOf(request, of)
      if (settled?.state === 'taken') return settled
      // Not for a while: it can be answered again meanwhile, and what became of this is said once somebody can.
      if (!settled && !refused(failure)) {
        asked = true
        void store.whenKnown(request, of).then((later) => {
          if (later?.state === 'taken') taken(later)
          else letOff()
        })
      }
      throw failure
    }))
  } catch (failure) {
    if (!asked) letOff()
    // The card says it, where it still stands: answered elsewhere meanwhile, it is gone.
    if (question.value?.id === ask.id) throw failure
    // (Nor where it may be another time it was answered from here that it went with.)
    if (latest() && ![...tries].some((each) => each !== request)) said.value = describeAnswerError(failure, tt, te)
    return
  }
  if (!store.live) void store.loadSessions()
}
watch([question, commission], ([now, by], [before, was]) => {
  if (now === before) return
  const glide = shell.value && glideOf(shell.value)
  if (now && !before) quiet.value = Date.now() - typedAt.value < TYPED_LATELY_MS ? DEAF_MS : 0
  // Gone without an answer from here: from another window, from the small window on the main page, or by her.
  if (!now && before && before.id !== given.value && before.id !== answering.value) {
    const settled = store.settled.get(session)
    const same = settled?.question_id === before.id ? settled : null
    const choice = same?.choice ?? ''
    // Put down as stopped or failed, or something else in hand by now: it may have gone with the work, and only the host can say that it was
    // answered. (Nor by whom, where an answer had gone from here: begun anew since, it knows nothing of that any more.)
    const went = by !== was || ['cancelled', 'failed'].includes(row.value?.commission?.status ?? '')
    elsewhere.value = same?.state === 'withdrawn' ? t('ask.withdrawn')
      : went && last === before.id ? ''
      : choice && has(`ask.choices.${choice}`) ? t('ask.elsewhereWith', { choice: t(`ask.choices.${choice}`) })
        : same || !went ? t('ask.elsewhere') : ''
    if (clearing) clearTimeout(clearing)
    clearing = elsewhere.value === '' ? null : setTimeout(() => {
      const from = shell.value && glideOf(shell.value)
      elsewhere.value = ''
      void grow(from)
    }, ELSEWHERE_MS)
  } else if (now) elsewhere.value = ''
  void grow(glide)
})
/** One shell that grows and shrinks, not one thing put in another's place. */
async function grow(glide: Glide | null) {
  await nextTick()
  // Whoever answered goes on typing: the input has the keys again.
  if (!question.value && !elsewhere.value && (document.activeElement === document.body || shell.value?.contains(document.activeElement))) composer.value?.focus()
  const style = getComputedStyle(document.documentElement)
  const base = style.getPropertyValue('--nk-t-base').trim()
  glide?.({ duration: parseFloat(base) * (base.endsWith('ms') ? 1 : 1000) || 200, easing: style.getPropertyValue('--nk-ease').trim() || 'ease' })
}
onBeforeUnmount(() => { if (clearing) clearTimeout(clearing) })

function send(text: string, how: Say | 'start') {
  letGo()
  void store.say(session, text, how)
}
/** What the user took back is on record with the host already, and could not be stopped: said where it can be tried again. */
watch([() => store.unstopped, hold], ([failed, held]) => {
  if (!failed || failed.commission !== held.commission) return
  // Gone on with elsewhere since, it is another run of it, which nobody wanted to stop.
  if (failed.run === null || held.run === null || failed.run === held.run) held.unstopped = describe(failed.failure)
  store.unstopped = null
}, { immediate: true })
async function back(id: number) {
  store.takeBack(id)
  await nextTick()
  composer.value?.focus(true)
}
/** What waits for its turn is being taken back: once at a time. */
const taking = computed(() => store.taking.has(session))
async function backWaiting(entry: BriefEntry) {
  if (taking.value) return
  const held = hold.value
  letGo()
  try {
    await store.takeBackWaiting(session, entry)
    await nextTick()
    composer.value?.focus(true)
  } catch (failure) {
    if (failure === unsure.value) return
    // It goes on as it did: there is nothing to stop once more.
    kept.value = consoleErrorCode(failure) === 'kept'
    // All of it is stopped with that: where it was not, it can be stopped once more, as after any other stop.
    if (!kept.value && entry.given && entry.commission === held.commission) held.unstopped = describe(failure)
    else said.value = describe(failure)
  }
}

/** What nobody heard, said once more: from the input, where the user sees to whom. */
async function sayAgain(texts: string[]) {
  store.sayAgain(session, texts)
  await nextTick()
  composer.value?.focus(true)
}

// -- what came of the work, and how much it took ----------------------------------------------------
const meter = useMeter(session, () => journal.value, () => row.value)
/** Little is left of the account it works with. */
const { said: quotaSaid, seen: quotaSeen } = useQuotaNote(() => meter.value, () => row.value, words)
const overview = useOverview()
const panel = ref<'task' | 'changes' | 'made' | null>(null)
/** What was opened of what was handed over, until its place is left. */
const viewed = shallowRef<Viewed | null>(null)
const bar = ref<InstanceType<typeof OverviewBar> | null>(null)
async function view(what: Viewed) {
  viewed.value = what
  panel.value = 'made'
  overview.show()
  // Put away until now, it is there after that.
  await nextTick()
  void bar.value?.focus()
}
provide(VIEW, view)
watch(panel, (now) => { if (now !== 'made') viewed.value = null })
const PANEL_W = `clamp(${PANEL.narrowest}px, 100% - ${PANEL.talk}px, ${PANEL.widest}px)`
/** Nothing was asked of it yet: there is nothing to show beside the conversation either. Of one that was put away, only what is opened. */
const place = computed(() => ((row.value?.commission && !row.value.archived) || viewed.value ? overview.place.value : 'off'))
const made = useMade(() => row.value, () => place.value !== 'off')
const task = computed(() => (journal.value && commission.value ? taskOf(journal.value, commission.value, made.value) : null))
watchEffect(() => { if (journal.value && commission.value && place.value !== 'off') readTask(journal.value, commission.value) })
/** What it handed over and the user has not seen: begun with how far they had read when they first came here, before being here moves that. */
watch(row, (now) => { if (now && !looked.has(session)) looked.set(session, now.read_cursor) }, { immediate: true, flush: 'sync' })
const fresh = computed(() => (task.value?.madeAt ?? 0) > (looked.get(session) ?? Infinity))
/** All of that is what the place shows: not what was opened of another turn. */
const shows = computed(() => (panel.value ? panel.value === 'made' && (!viewed.value || (viewed.value.commission === commission.value
  && task.value?.made.every((each) => viewed.value!.made.some((other) => other.id === each.id)))) : opened.made))
watchEffect(() => { if (fresh.value && place.value !== 'off' && shows.value) looked.set(session, task.value!.madeAt) })
const toUsage = () => void router.push({ name: 'AgencyUsage' })
const go = (to: string) => void router.push({ name: 'AgencySession', params: { session: to } })
const talk = ref<InstanceType<typeof TalkStream> | null>(null)
/** What a step of it did is shown where it was done. */
const show = ({ turn, entry }: Place) => { store.wanted = { session, turn, entry } }
/** Where they asked to be taken in it: there, once all of it is drawn. What lies over the conversation makes room for that. */
watch([() => store.wanted, talk, () => journal.value?.ready.value], ([place, there, ready]) => {
  if (place?.session !== session || !there || !ready) return
  overview.leave()
  void there.show(place)
}, { immediate: true, flush: 'post' })
/** Something they handed over is under way, and nobody else is going to tell them that it is over. */
const { open: askable } = useNoticeChoice()
const mayAsk = computed(() => askable.value && busy.value && row.value?.commission?.by_user === true)
const dock = ref<HTMLElement | null>(null)
const { height: dockHeight } = useElementSize(dock, undefined, { box: 'border-box' })
const dragging = ref(false)
function grab(event: PointerEvent) {
  if (event.button !== 0) return
  const edge = event.currentTarget as HTMLElement
  const from = event.clientX + overview.width.value
  dragging.value = true
  edge.setPointerCapture(event.pointerId)
  const move = (at: PointerEvent) => overview.setWidth(from - at.clientX)
  const drop = () => {
    dragging.value = false
    edge.removeEventListener('pointermove', move)
    edge.removeEventListener('pointerup', drop)
    edge.removeEventListener('pointercancel', drop)
  }
  edge.addEventListener('pointermove', move)
  edge.addEventListener('pointerup', drop)
  edge.addEventListener('pointercancel', drop)
}

// -- stop, and call back ---------------------------------------------------------------------------
async function stop() {
  const held = hold.value
  if (!stoppable.value || held.stopping) return
  letGo()
  Object.assign(held, { stopping: true, unstopped: '', tries: held.tries + 1 })
  // The question it waits on goes with it, whichever comes first, the push or the reply: it was not answered elsewhere.
  const left = question.value?.id ?? ''
  if (left) answering.value = left
  try {
    await stopCommission(held.commission, held.run)
    // Late, when the next question was answered as well: that one is not to come back.
    if (left && answering.value === left) given.value = left
    if (!store.live) await store.loadSessions()
  } catch (failure) {
    held.unstopped = describe(failure)
    // (An answer to it may have gone from here as well, of which nothing is known yet.)
    if (left && answering.value === left && !(last === left && tries.size)) answering.value = ''
  } finally {
    held.stopping = false
  }
}
const recalling = ref(false)
async function recall() {
  recalling.value = true
  letGo()
  try {
    const back = await recallFamiliar(session)
    await Promise.all([store.loadSessions(), store.loadArchived()])
    // Not away from another one that was opened meanwhile.
    const here = router.currentRoute.value.params.session === session
    if (here && back.session_id !== session) void router.replace({ name: 'AgencySession', params: { session: back.session_id } })
  } catch (failure) {
    said.value = describe(failure)
  } finally {
    recalling.value = false
  }
}
</script>

<style scoped>
.session { position: relative; display: grid; grid-template-columns: minmax(0, 1fr); min-height: 0; }
.session[data-overview="side"] { grid-template-columns: minmax(0, 1fr) var(--overview-w); }
.session.is-dragging { cursor: col-resize; user-select: none; }
.session__overview { position: relative; display: grid; grid-template-rows: minmax(0, 1fr); grid-template-columns: minmax(0, 1fr); min-width: 0; min-height: 0; }
/* No room beside the conversation: it lies over its right edge, on glass of its own. The input and what is under it stay free. */
.session[data-overview="over"] .session__overview { position: absolute; inset: 0 0 var(--dock-h) auto; z-index: 4; width: min(var(--overview-w), 100% - 48px); padding: 12px 0 0 16px; border-radius: var(--nk-r-card) 0 0 var(--nk-r-card); background: var(--nk-surface-solid); box-shadow: var(--nk-shadow-2), 0 0 0 .75px var(--nk-card-edge); }
.session__edge { position: absolute; left: -8px; top: 0; bottom: 0; z-index: 5; width: 8px; cursor: col-resize; touch-action: none; outline: none; }
.session__edge::after { content: ""; position: absolute; inset: 0 3px; border-radius: 2px; background: var(--nk-line-strong); opacity: 0; transition: opacity var(--nk-t-base) var(--nk-ease); }
.session__edge:is(:hover, :focus-visible)::after, .session.is-dragging .session__edge::after { opacity: .5; }
.overview-enter-active { transition: opacity var(--nk-t-base) var(--nk-ease), translate var(--nk-t-base) var(--nk-ease); }
.overview-leave-active { transition: opacity calc(var(--nk-t-base) * .4) var(--nk-ease); }
.overview-enter-from { opacity: 0; translate: var(--nk-side-shift) 0; }
.overview-leave-to { opacity: 0; }
@media (prefers-reduced-motion: reduce) { .overview-enter-active, .overview-leave-active, .session__edge::after { transition: none; } }
.session__talk { display: grid; grid-template-rows: minmax(0, 1fr) auto; grid-template-columns: minmax(0, 1fr); min-width: 0; min-height: 0; }
.session__dock { padding: 4px 0 12px; }
.session__col { width: min(720px, 100% - 48px); margin-inline: auto; }
.session__gone { display: flex; align-items: center; gap: 12px; align-self: center; justify-self: center; max-width: 640px; margin: 0; overflow-wrap: anywhere; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.session__gone .nk-star { width: 10px; height: 10px; color: var(--nk-primary); }
.session__elsewhere { display: flex; align-items: center; justify-content: space-between; gap: 16px; min-height: 54px; margin: 0; padding: 10px 18px; border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-card); background: var(--nk-surface-solid); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.session__draft { display: flex; align-items: center; gap: 8px; height: 34px; margin: 6px 0 0; padding: 0 12px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.session__draft span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.session__draft em { font-style: normal; color: var(--nk-ink-2); }
.session__under { height: 40px; }
.aside { position: relative; margin-bottom: 10px; padding: 14px 44px 14px 18px; border-radius: var(--nk-r-card); background: var(--nk-surface-solid); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-shadow-1); }
.aside__asked { margin: 0 0 6px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.aside__said { max-height: 30vh; overflow-y: auto; font-size: var(--nk-fs-sm); line-height: 1.7; }
.aside__wait, .aside__bad { display: flex; align-items: center; gap: 8px; margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.aside__wait .nk-star { width: 10px; height: 10px; color: var(--nk-primary); }
.aside__bad { color: var(--nk-danger); }
.aside__x { position: absolute; right: 8px; top: 8px; }
</style>
