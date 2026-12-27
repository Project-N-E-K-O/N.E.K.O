<template>
  <div v-if="view.files.length || view.artifacts.length || trouble || unsaid.length" class="tail">
    <ul v-if="files.length" class="tail__files" data-testid="turn-files">
      <li v-for="file in files" :key="file.path">
        <NekoIcon :icon="iconFile" class="tail__icon" /><span class="tail__path">{{ file.path }}</span>
        <span class="tail__count">
          <span v-if="file.status === 'deleted'" class="minus">{{ t('tail.gone') }}</span>
          <span v-else-if="file.status === 'added'" class="plus">{{ t('tail.new') }}</span>
          <template v-else><span v-if="file.added" class="plus">+{{ file.added }}</span><span v-if="file.deleted" class="minus">−{{ file.deleted }}</span></template>
        </span>
      </li>
      <li v-if="view.files.length > SHOWN && !all"><button type="button" class="textlink" @click="all = true">{{ n('tail.moreFiles', view.files.length - SHOWN) }}</button></li>
    </ul>
    <MadeList v-if="view.artifacts.length" look="talk" :commission="view.commission ?? ''" :made="view.artifacts" data-testid="turn-made" @open="(at, file) => look?.({ commission: view.commission ?? '', made: view.artifacts, at, file })" />
    <!-- An answer that was never heard, of what got done all the same: there is no card to say so in. -->
    <p v-if="!trouble && unsaid.length" class="tail__unsaid" data-testid="turn-unsaid">
      <SaidText :text="words.said('trouble.unsaid.plain', {}, unsaid.length)" /><button v-if="!row.archived" type="button" class="trouble__back" :disabled="store.isDrafted(row.id, unsaid)" data-testid="turn-unsaid-back" @click="emit('again-said', unsaid)">{{ t('composer.takeBack') }}</button>
    </p>
    <!-- What went wrong, why, and what can be done about it. -->
    <div v-if="trouble" class="trouble" :data-trouble="trouble.kind" data-testid="turn-trouble">
      <strong><span v-if="trouble.kind !== 'stopped'" class="nk-fam__mark nk-fam__mark--bad trouble__mark" aria-hidden="true"><NekoIcon :icon="iconExclaim" class="nk-icon--bold" /></span>{{ trouble.what }}</strong>
      <p v-if="trouble.why"><SaidText :text="trouble.why" /></p>
      <p v-if="trouble.how">{{ trouble.how }}</p>
      <p v-for="line in unsaidLines" :key="line.id" class="trouble__unsaid" :data-testid="line.id">
        <SaidText :text="line.said" />
        <button v-if="line.back && !row.archived" type="button" class="trouble__back" :disabled="store.isDrafted(row.id, line.texts)" :data-testid="`${line.id}-back`" @click="emit('again-said', line.texts)">{{ t('composer.takeBack') }}</button>
      </p>
      <div v-if="ways.length" class="trouble__acts">
        <button v-for="one in ways" :key="one.id" type="button" class="nk-btn nk-btn--sm" :class="one.main ? 'nk-btn--primary' : 'nk-btn--secondary'" :disabled="busy || (one.id !== 'signin' && store.handingOver.has(row.id))" :data-testid="`trouble-${one.id}`" @click="act(one.id)">
          <span>{{ one.word }}</span>
        </button>
        <span v-if="said" class="trouble__said" role="status">{{ said }}</span>
        <span v-else-if="wait" class="trouble__wait" role="status" data-testid="trouble-wait">{{ wait }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { iconExclaim, iconFile } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { describeConsoleError } from '@/components/power/powerFormat'
import SaidText from './SaidText.vue'
import MadeList from '../board/MadeList.vue'
import { VIEW } from '../here'
import { useBuiltin } from '../journal/client'
import type { TurnView } from '../journal/turns'
import type { AskEntry, BriefEntry, SessionRow } from '../journal/types'
import { kindOf } from '../kinds'
import { accountStop } from '../sessions/status'
import { useAgencyStore } from '../store'
import { strong } from '../strong'
import { backWords, signInName, spentUntil } from '../summon/accounts'
import { checkAccount } from '../summon/client'
import { useWords } from '../words'
import { useOutsideWords } from '../outside/words'

/** What came of a turn: the files it changed, what it handed over; and a word on one that did not get done. */
const props = defineProps<{ view: TurnView; row: SessionRow; latest: boolean }>()
const emit = defineEmits<{ 'again-said': [texts: string[]] }>()
const words = useWords()
const { t, n, has } = words
const { t: tt, te } = useI18n()
const store = useAgencyStore()
const router = useRouter()
const notTakenUp = useOutsideWords()
const SHOWN = 6
const all = ref(false)
const look = inject(VIEW, null)
const files = computed(() => (all.value ? props.view.files : props.view.files.slice(0, SHOWN)))

const stuck = computed(() => {
  const commission = props.row.commission
  return props.latest && commission && commission.id === props.view.commission ? commission.stuck_on_runtime ?? null : null
})
/** Why, in the page's own words where it has some; what the host wrote is for people who know its names. */
const whyOf = (code: string | null | undefined, reason: string) => (code && has(`trouble.why.${code}`) ? t(`trouble.why.${code}`) : notTakenUp(code) || reason)
/** What it was told before it began, but for what nobody is to be told any more: the user took that back, or had it do something else. */
const standing = computed(() => props.view.briefs.filter((each) => !each.given_up))
const last = computed(() => standing.value[standing.value.length - 1])
/** What the user said, for one that has nothing else to go by: an answer with what was asked. */
const whole = (each: BriefEntry) => [each.asked, each.text].map((text) => text?.trim()).filter(Boolean).join('\n')
const asked = computed(() => (last.value ? whole(last.value) : ''))
/** All of that, for one that hears of nothing else: what it was given, and what changed that. */
const handed = computed(() => standing.value.map(whole).filter(Boolean).join('\n\n'))
interface Trouble { kind: string; what: string; why: string; how: string; acts: { id: 'act' | 'signin' | 'another' | 'house'; word: string; main?: boolean }[] }
/**
 * Its sign-in stands in the way: what of it, and the ways on. All of them are the user's to take, and
 * none stands out where another sign-in would do: we never change to one, nor say that it is what to do.
 */
const stopped = computed(() => {
  const from = stuck.value ?? (props.view.end === 'blocked' ? props.view : null)
  // That its sign-in is gone by now is said where it stands so, and not of what stopped it back then.
  const stop = accountStop(from?.code, stuck.value ? props.row.account : { ...props.row.account!, gone: false })
  return from && stop ? { stop, code: from.code, kind: stuck.value?.wanted ?? props.row.runtime, account: from.account ?? null, back: from.resets_at ?? null } : null
})
/** When it stopped, not when it began: it may well have been told in between that there was something left. */
const stoppedAt = computed(() => props.view.endedAt ?? props.view.at)
const isAhead = (at: number | null): at is number => at !== null && at > Date.now() / 1000
function ofAccount(): Trouble | null {
  const from = stopped.value
  if (!from) return null
  const { stop } = from
  // Of the model set up with us: what is amiss with it, in the words the other pages have for that.
  const which = stop === 'model' ? whyOf(from.code, '') : from.account && stop !== 'gone' ? t('kinds.stuck.which', { account: signInName(from.account, words) }) : ''
  const back = stop === 'quota' && isAhead(from.back) ? strong(t('kinds.stuck.back', { when: backWords(from.back, words) })) : ''
  const carry = asked.value && stop !== 'gone' ? [{ id: 'act' as const, word: t('kinds.stuck.carry') }] : []
  // One that another sent out is that one's to give to somebody else.
  const another = asked.value && !props.row.parent_id ? [{ id: 'another' as const, word: t('kinds.stuck.another'), main: stop === 'gone' }] : []
  // Not of what was only out of its quota for now: then it is to go on where it was.
  const house = (stop === 'gone' || stop === 'model') && stuck.value?.builtin ? [{ id: 'house' as const, word: t('trouble.useHouse') }] : []
  return {
    kind: 'account', what: t(`kinds.stuck.${stop}.what`), why: [which, back].filter(Boolean).join(' · '), how: t(`kinds.stuck.${stop}.how`),
    acts: stop === 'login' || stop === 'key' ? [{ id: 'signin', word: t(stop === 'key' ? 'kinds.page.menu.key' : 'kinds.stuck.signin'), main: true }, ...carry]
      : stop === 'either' ? [...carry.map((one) => ({ ...one, main: true })), { id: 'signin', word: t('kinds.stuck.signin') }]
        : stop === 'model' ? [...carry.map((one) => ({ ...one, main: true })), ...house] : [...carry, ...another, ...house],
  }
}
const trouble = computed((): Trouble | null => {
  const account = ofAccount()
  if (account) return account
  if (stuck.value) {
    const kind = kindOf(stuck.value.wanted).full ?? t('kind.house')
    return { kind: 'stuck', what: t('trouble.stuck', { kind }), why: whyOf(stuck.value.code, stuck.value.reason), how: t('trouble.stuckHow', { kind }), acts: [{ id: 'act', word: t('trouble.useHouse'), main: true }] }
  }
  const { end } = props.view
  const why = whyOf(props.view.code, props.view.reason)
  // Without words it was told there is nothing to try again with.
  const again: Trouble['acts'] = asked.value ? [{ id: 'act', word: t('trouble.again') }] : []
  if (end === 'failed') return { kind: 'failed', what: t('trouble.failed'), why, how: '', acts: again }
  if (end === 'blocked') return { kind: 'blocked', what: t('trouble.blocked'), why, how: '', acts: again }
  if (end === 'stopped') return { kind: 'stopped', what: t('trouble.stopped'), why: '', how: '', acts: [] }
  return null
})
/** The ways on that stand below. */
const ways = computed(() => (props.latest && !props.row.archived ? trouble.value?.acts ?? [] : []))
/**
 * What the user said, or answered, and it does not have. The last it was told before it began is left out only where a way on below says it once
 * more; to hand it to another familiar says all of that. Where there is no card, what was said has the way back beside itself, and an answer has it here. `lost`: nobody
 * is to be told it any more, so that no way on takes it along.
 */
const unheard = computed(() => {
  const { briefs, pieces } = props.view
  const again = ways.value.some((each) => each.id === 'act' && trouble.value!.kind !== 'stuck')
  const all = !again && ways.value.some((each) => each.id === 'another')
  const later = pieces.flatMap((piece): (BriefEntry | AskEntry)[] => (piece.kind === 'brief' ? (trouble.value ? [piece.entry] : []) : piece.kind === 'process' ? piece.steps.filter((step) => step.type === 'ask') : []))
  return [...(!trouble.value ? briefs.filter((each) => each.asked) : all ? briefs.filter((each) => each.given_up) : again ? briefs.filter((each) => each !== last.value) : briefs), ...later].filter((entry) => entry.unsaid)
    .map((entry) => ({ text: (entry.type === 'ask' ? entry.answer : entry.text) ?? '', lost: entry.given_up === true })).filter(({ text }) => text && !store.isSaidSince(props.view.id, text))
})
/**
 * Whether the way on that stands below takes it along: what is given to one of the house goes on as the same thing, and what is tried again
 * is told all that was not heard; what is handed to another familiar is not. Only where the house is the one way on there is nothing to put back.
 */
const unsaidWay = computed(() => {
  const house = ways.value.find((each) => each.id === 'house' || (each.id === 'act' && trouble.value!.kind === 'stuck'))
  const act = house ?? ways.value.find((each) => each.id === 'act')
  return { way: act ? 'told' : 'plain', act: act?.word ?? '', back: !house || ways.value.length > 1 }
})
/** What the way on takes along, or all of it where there is none. */
const unsaid = computed(() => unheard.value.filter(({ lost }) => !lost || unsaidWay.value.way === 'plain').map(({ text }) => text))
const lost = computed(() => (unsaidWay.value.way === 'plain' ? [] : unheard.value.filter((each) => each.lost).map(({ text }) => text)))
const unsaidLines = computed(() => [
  { id: 'turn-unsaid', texts: unsaid.value, said: words.said(`trouble.unsaid.${unsaidWay.value.way}`, { act: unsaidWay.value.act }, unsaid.value.length), back: unsaidWay.value.back },
  { id: 'turn-lost', texts: lost.value, said: words.said('trouble.unsaid.plain', {}, lost.value.length), back: true },
].filter(({ texts }) => texts.length))
const busy = ref(false)
const said = ref('')
/** What is being waited for, where carrying on now would only end as it did. */
const wait = ref('')
let pressed = false
/** Its program is asked first, which uses nothing up: the user may have signed in meanwhile, or there may be something left again before its time. */
async function stillStopped(): Promise<string> {
  const { stop, kind, account, back } = stopped.value!
  // Nobody can say (a key is not seen to be good before it is worked with): it is tried, and says so again.
  if (stop === 'either' || stop === 'key' || stop === 'model') return ''
  const read = account ? await checkAccount(kind, account.id).then((answer) => answer.account, () => null) : null
  if (stop === 'login') return read && read.state !== 'ok' && read.state !== 'unknown' ? t('kinds.stuck.notSignedIn') : ''
  const spent = read && spentUntil(read)
  if (read?.quota && read.quota.read_at > stoppedAt.value) return !spent ? '' : isAhead(spent.at) ? t('kinds.stuck.notBackUntil', { when: backWords(spent.at, words) }) : t('kinds.stuck.notBack')
  // What was read before it stopped says nothing of now, and many a program says what is left only while it is at work.
  // Then all there is to go by is when it was to be back; whoever asks a second time may know better, and it is tried.
  if (!isAhead(back) || pressed) return ''
  pressed = true
  return t('kinds.stuck.notDueYet', { when: backWords(back, words) })
}
async function act(what: Trouble['acts'][number]['id']) {
  if (busy.value) return
  const { row } = props
  if (what === 'signin') {
    const { kind, stop, account } = stopped.value!
    // Of the sign-in that was there before us nothing is known to be wrong then: that it is to be signed in to is said along.
    return void router.push({ name: 'AgencyKind', params: { kind }, ...(stop === 'either' && (account?.id ?? 'own') === 'own' ? { query: { signin: '1' } } : {}) })
  }
  if (what === 'another') {
    const { kind, stop, account, back } = stopped.value!
    // Come back for the same, they find it as they left it there.
    const { text } = store.handing?.session === row.id && store.handing.of === handed.value ? store.handing : { text: handed.value }
    store.handing = { session: row.id, kind, text, of: handed.value, workdir: row.workdir ?? '', spent: stop === 'quota' && account ? { id: account.id, at: back, since: stoppedAt.value } : null }
    return void router.push({ name: 'AgencySummon', query: { kind, hand: row.id } })
  }
  busy.value = true
  said.value = ''
  wait.value = ''
  try {
    if (what === 'act' && stopped.value && (wait.value = await stillStopped())) return
    if (trouble.value?.kind === 'stuck' || what === 'house') {
      await useBuiltin(props.view.commission ?? '')
      if (!store.live) await store.loadSessions()
    } else {
      await store.say(row.id, asked.value, 'start', last.value?.id)
    }
  } catch (failure) {
    said.value = describeConsoleError(failure, tt, te)
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.tail { display: grid; grid-template-columns: minmax(0, 1fr); row-gap: 12px; margin-top: 4px; }
.tail__files { display: grid; row-gap: 4px; margin: 0; padding: 0; list-style: none; }
.tail__files li { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 24px; }
.tail__icon { width: 14px; height: 14px; color: var(--nk-ink-3); }
.tail__path { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: 400 12.5px/1.5 var(--nk-font-mono); letter-spacing: 0; }
.tail__count { display: inline-flex; flex: none; gap: 6px; font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; color: var(--nk-ink-3); }
.plus { color: var(--nk-ok); }
.minus { color: var(--nk-danger); }
.textlink { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.textlink:hover { color: var(--nk-hover-ink); text-decoration: underline; text-underline-offset: 3px; }
.trouble { display: grid; justify-items: start; row-gap: 4px; padding: 14px 18px 16px; border-radius: var(--nk-r-card); background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); }
.trouble > strong { display: flex; align-items: center; gap: 9px; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.trouble p { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.trouble > .trouble__unsaid { margin-top: 4px; color: var(--nk-ink); }
.tail__unsaid { margin: 0; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.trouble__back { margin-inline-start: 14px; padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; }
.trouble__back:hover:not(:disabled) { text-decoration: underline; text-underline-offset: 3px; }
.trouble__back:disabled { cursor: default; opacity: .5; }
.trouble__acts { display: flex; align-items: center; gap: 12px; margin-top: 10px; }
.trouble__mark { position: static; flex: none; }
.trouble__wait { color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.trouble__said { color: var(--nk-danger); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.trouble[data-trouble="stopped"] { padding: 0; background: none; box-shadow: none; }
.trouble[data-trouble="stopped"] > strong { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
