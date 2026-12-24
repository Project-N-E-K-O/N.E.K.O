<template>
  <!-- The conversation and, beside it, the place kept for what came of the work (the overview, a later step): `data-overview`
       is `off` until there is something to show there, `side` on a wide window, `over` where it lies over the talk. -->
  <div class="session" data-overview="off" data-testid="agency-session">
    <div class="session__talk">
      <p v-if="theirs && !shown" class="session__gone" role="status" data-testid="outside-reading">
        <template v-if="unread"><span>{{ t('outside.talk.unread', { why: whyOf(unread) }) }}</span><button type="button" class="nk-btn nk-btn--secondary nk-btn--sm" @click="read"><span>{{ t('outside.talk.again') }}</span></button></template>
        <template v-else><i class="nk-star" />{{ t('outside.talk.reading', { kind: kindName }) }}</template>
      </p>
      <TalkStream v-else-if="journal && row" :key="store.again" :journal="journal" :row="row" @back="back" />
      <p v-else-if="absent" class="session__gone">{{ absent }}</p>
      <div v-else />
      <div v-if="row" class="session__dock">
        <div class="session__col">
          <div v-if="aside" class="aside nk-surface-enter" role="status" data-testid="aside">
            <p class="aside__asked">{{ aside.question }}</p>
            <p v-if="aside.state === 'asking'" class="aside__wait"><i class="nk-star" />{{ t('composer.asking') }}</p>
            <p v-else-if="aside.state === 'failed'" class="aside__bad">{{ aside.failure ? describe(aside.failure) : t('composer.asideFailed') }}</p>
            <ProseText v-else :text="aside.answer" class="aside__said" />
            <button type="button" class="nk-winbtn aside__x" :aria-label="t('composer.letGo')" @click="store.aside = null"><NekoIcon :icon="iconX" :size="14" /></button>
          </div>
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
          <p v-if="wrong" class="session__draft is-bad" role="status">{{ wrong }}</p>
          <p v-if="(question || elsewhere) && draft.trim()" class="session__draft" data-testid="draft-kept"><NekoIcon :icon="iconEdit" :size="14" /><span>{{ t('composer.kept') }}<em>{{ t('composer.quoted', { text: draft.trim() }) }}</em></span></p>
          <UnderBar v-else-if="!wrong && !question && !elsewhere" :row="row" :abilities="abilities" />
          <div v-else-if="!wrong" class="session__under" />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, provide, ref, shallowReactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { iconEdit, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { answerCommission, consoleErrorCode, recallFamiliar, stopCommission } from '@/api/console'
import type { BoardAsk } from '@/api/console'
import { answerBody, describeAnswerError } from '@/components/power/ask'
import type { GivenAnswer } from '@/components/power/ask'
import { describeConsoleError } from '@/components/power/powerFormat'
import AskCard from './components/AskCard.vue'
import ComposerBox from './components/ComposerBox.vue'
import ProseText from './components/ProseText'
import TalkStream from './components/TalkStream.vue'
import UnderBar from './components/UnderBar.vue'
import { glideOf } from './glide'
import type { Glide } from './glide'
import { SESSION } from './here'
import { kindOf } from './kinds'
import { sessionOf, useOutsideStore } from './outside/store'
import type { Refusal } from './outside/store'
import { useOutsideWords } from './outside/words'
import { useAgencyStore } from './store'
import type { Say } from './store'
import { useWords } from './words'

/** One familiar's conversation, and below it the place where the user talks to it, or answers it. */
const { t, has } = useWords()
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
  || store.sent.some((item) => item.session === session))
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
const notTakenUp = useOutsideWords()
const describe = (failure: unknown) => notTakenUp(consoleErrorCode(failure)) || describeConsoleError(failure, tt, te)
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
const IN_HAND = new Set(['queued', 'working', 'waiting_user', 'resting'])
const busy = computed(() => IN_HAND.has(row.value?.commission?.status ?? ''))
const commission = computed(() => row.value?.commission?.id ?? '')
const draft = computed({ get: () => store.drafts[session] ?? '', set: (text) => { store.drafts[session] = text } })
const aside = computed(() => (store.aside?.session === session ? store.aside : null))
const said = ref('')
const toStop = computed(() => (busy.value || row.value?.commission?.status === 'cancelled' ? commission.value : ''))
/**
 * What is known of stopping what is in hand. Another one with each thing taken in hand, the same commission taken up again
 * included, also when it only made room for another: a reply that comes late goes where it was asked for, and says nothing of
 * what the button stops by then. At rest it is in hand still: what was to be stopped, and was not, wakes up again. Put down as
 * stopped, which is for good, it is the same one too: the host writes that first and closes what works on it afterwards. Where
 * that failed it is said, before or after the row has changed, and it can be stopped once more: the host closes what is left.
 */
const hold = computed(() => shallowReactive({ commission: toStop.value, stopping: false, unstopped: '' }))
const stoppable = computed(() => busy.value || hold.value.stopping || Boolean(hold.value.unstopped))
const wrong = computed(() => [said.value, hold.value.unstopped].filter(Boolean).join(' '))
/**
 * Something else is done: what went wrong before that is over. Not that something put down as stopped is still open, which
 * nothing but this keeps the button for: until it is stopped, or something else is in hand.
 */
function letGo(of = hold.value) {
  said.value = ''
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

async function answer(what: GivenAnswer, andStop: boolean) {
  const ask = question.value
  const of = commission.value
  const held = hold.value
  if (!ask) return
  const mine = ask.id ?? ''
  answering.value = mine
  // Its reply may come late, when the next question was answered as well: then nothing is said of this one any more.
  const latest = () => answering.value === mine
  try {
    // To stop it as well is one thing with the answer: the host knows which run it was that asked.
    const done = await answerCommission(of, { ...answerBody(what, ask), ...(andStop && { then_stop: true }) })
    if (latest()) {
      letGo(held)
      if (done?.note_taken === false) said.value = tt('power.ask.noteLost')
      if (andStop && !done?.stopped) held.unstopped = t('ask.notStopped')
      given.value = mine
    }
  } catch (failure) {
    const last = latest()
    if (last) answering.value = ''
    // The card says it, where it still stands: answered elsewhere meanwhile, it is gone.
    if (question.value?.id === ask.id) throw failure
    if (last) said.value = describeAnswerError(failure, tt, te)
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
    // Put down as stopped, or something else in hand by now: it may have gone with the work, and only the host can say that it was answered.
    const went = by !== was || row.value?.commission?.status === 'cancelled'
    elsewhere.value = same?.state === 'withdrawn' ? t('ask.withdrawn')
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
async function back(id: number) {
  store.takeBack(id)
  await nextTick()
  composer.value?.focus()
}

// -- stop, and call back ---------------------------------------------------------------------------
async function stop() {
  const held = hold.value
  if (!stoppable.value || held.stopping) return
  letGo()
  Object.assign(held, { stopping: true, unstopped: '' })
  // The question it waits on goes with it, whichever comes first, the push or the reply: it was not answered elsewhere.
  const left = question.value?.id ?? ''
  if (left) answering.value = left
  try {
    await stopCommission(held.commission)
    // Late, when the next question was answered as well: that one is not to come back.
    if (left && answering.value === left) given.value = left
    if (!store.live) await store.loadSessions()
  } catch (failure) {
    held.unstopped = describe(failure)
    if (left && answering.value === left) answering.value = ''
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
.session { display: grid; grid-template-columns: minmax(0, 1fr); min-height: 0; }
.session__talk { display: grid; grid-template-rows: minmax(0, 1fr) auto; grid-template-columns: minmax(0, 1fr); min-width: 0; min-height: 0; }
.session__dock { padding: 4px 0 12px; }
.session__col { width: min(720px, 100% - 48px); margin-inline: auto; }
.session__gone { display: flex; align-items: center; gap: 12px; align-self: center; justify-self: center; max-width: 640px; margin: 0; overflow-wrap: anywhere; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.session__gone .nk-star { width: 10px; height: 10px; color: var(--nk-primary); }
.session__elsewhere { display: flex; align-items: center; justify-content: space-between; gap: 16px; min-height: 54px; margin: 0; padding: 10px 18px; border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-card); background: var(--nk-surface-solid); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.session__draft { display: flex; align-items: center; gap: 8px; height: 34px; margin: 6px 0 0; padding: 0 12px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.session__draft span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.session__draft em { font-style: normal; color: var(--nk-ink-2); }
.session__draft.is-bad { height: auto; min-height: 34px; color: var(--nk-danger); }
.session__under { height: 40px; }
.aside { position: relative; margin-bottom: 10px; padding: 14px 44px 14px 18px; border-radius: var(--nk-r-card); background: var(--nk-surface-solid); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-shadow-1); }
.aside__asked { margin: 0 0 6px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.aside__said { max-height: 30vh; overflow-y: auto; font-size: var(--nk-fs-sm); line-height: 1.7; }
.aside__wait, .aside__bad { display: flex; align-items: center; gap: 8px; margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.aside__wait .nk-star { width: 10px; height: 10px; color: var(--nk-primary); }
.aside__bad { color: var(--nk-danger); }
.aside__x { position: absolute; right: 8px; top: 8px; }
</style>
