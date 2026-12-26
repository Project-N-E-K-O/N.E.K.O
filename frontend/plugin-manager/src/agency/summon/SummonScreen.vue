<template>
  <div class="summon" :class="`summon--${step}`" data-testid="summon">
    <SummonHead :title="title" :note="t('kinds.who.step', { n: step === 'who' ? 1 : step === 'what' && brought ? 3 : 2 })" @back="back" />
    <div v-if="row" class="summon__cols">
      <KindRoster v-if="step === 'who'" :rows="rows" :model-value="chosen" @update:model-value="choose" @take="take" />
      <FamiliarForm v-else-if="step === 'what'" :model-value="form" class="summon__form" :busy="busy" :presets="presets" @fill="fill" @pick="pick" />
      <BringIn v-else :key="`${row.name} ${state === 'signin'}`" :row="row" :looking="looking" class="summon__form" @look="look" />
      <KindStage v-if="step === 'who'" :key="row.name" :row="row" :accounts="accounts" :account="account" :standing="hasSignIns(row) ? standing : 'there'" @again="reread" @update:account="pickAccount" @take="take" @more="router.push({ name: 'AgencyKind', params: { kind: row.name }, query: hand ? { hand: hand.session } : {} })" />
      <section v-else class="summon__one">
        <KindFigure :kind="row.name" :state="state" />
        <h2 :class="{ 'is-latin': kind.full }">{{ kind.full ?? t('kind.house') }}</h2>
        <p v-if="step === 'what' && using">{{ t('kinds.what.using', { account: using }) }}</p>
        <p v-else>{{ t(`kinds.about.${aboutOf(row.name)}`) }}</p>
        <button v-if="step === 'what'" type="button" class="nk-btn nk-btn--primary" :disabled="!form.name.trim() || !!busy || (!!hand && (store.handing !== hand || store.handingOver.has(hand.session))) || (unsettled && standing === 'reading')" :aria-busy="busy === 'make'" data-testid="summon-make" @click="make"><span>{{ t(hand ? 'kinds.what.summonFor' : 'kinds.what.summon') }}</span></button>
        <p v-if="trouble" class="summon__trouble" role="alert" data-testid="summon-trouble">{{ trouble }}</p>
      </section>
    </div>
    <p v-else-if="failure" class="summon__failed" role="status">{{ describeConsoleError(failure, tt, te) }}<button type="button" class="summon__again" data-testid="summon-again" @click="read">{{ t('turn.readAgain') }}</button></p>
    <AgencyGuide v-if="row" class="summon__her" :say="say" small="(max-width: 1380px), (max-height: 700px)" />
  </div>
</template>

<script setup lang="ts">
import './catalog'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { consoleErrorCode, draftFamiliar, getCommissionDetail, getTemplates, makeFamiliar, pickDirectory } from '@/api/console'
import type { FamiliarTemplate } from '@/api/console'
import { describeConsoleError } from '@/components/power/powerFormat'
import AgencyGuide from '../components/AgencyGuide.vue'
import KindFigure from '../components/KindFigure.vue'
import { startCommission } from '../journal/client'
import { kindOf } from '../kinds'
import { useAgencyStore } from '../store'
import { strong } from '../strong'
import { useNow } from '../useNow'
import { useWords } from '../words'
import { accountName, bestOf, usable, usedUp, useAccounts } from './accounts'
import type { KindAccount } from './accounts'
import BringIn from './BringIn.vue'
import { aboutOf } from './catalog'
import { askOwn, listKinds, readKind } from './client'
import FamiliarForm from './FamiliarForm.vue'
import KindRoster from './KindRoster.vue'
import KindStage from './KindStage.vue'
import { asksOf, canCome, hasSignIns, isBroken, saidOfBroken, stateOf } from './kindRow'
import type { KindRow } from './kindRow'
import { refusedWords } from './refused'
import SummonHead from './SummonHead.vue'

/** Who comes, what for, and, for one that was never here, how it gets here: one thing on the screen at a time. */
const words = useWords()
const { t } = words
const { t: tt, te } = useI18n()
const store = useAgencyStore()
const route = useRoute()
const router = useRouter()
const rows = ref<KindRow[]>([])
const chosen = ref(String(route.query.kind ?? ''))
const account = ref<string | null>(null)
const step = ref<'who' | 'what' | 'bring'>((route.query.step as 'what') ?? 'who')
/** Sent here for somebody to take over what another could not go on with: it is given to them as soon as they are here. */
const hand = store.handing && store.handing.session === route.query.hand ? store.handing : null
const form = reactive({ about: hand?.text ?? '', name: '', title: '', preset: 'general', duty: '', description: '', rules: '', workdir: hand?.workdir ?? '' })
const row = computed(() => rows.value.find((each) => each.name === chosen.value) ?? rows.value[0])
const kind = computed(() => kindOf(row.value?.name ?? 'builtin'))
const state = computed(() => (row.value ? stateOf(row.value) : 'house'))
const { accounts: listed, last, standing, again } = useAccounts(computed(() => (row.value && hasSignIns(row.value) ? row.value.name : null)))
const now = useNow()
/** Which one that was, until it is full again. */
const spent = computed(() => (hand?.spent && row.value?.name === hand.kind && !(hand.spent.at !== null && hand.spent.at <= now.value) ? hand.spent : null))
const accounts = computed(() => (spent.value ? listed.value.map((each) => (each.id === spent.value!.id ? usedUp(each, spent.value!) : each)) : listed.value))
// Read again while one is signed in to: what was picked stays picked as long as it can be.
// The one it begins with is ours to reckon only until the user picked one, or went on with that: from then on no other is put in its place.
const picked = ref<string | null>(null)
const canUse = (id: string | null) => accounts.value.some((each) => each.id === id && usable(each))
watch(accounts, (now) => {
  if (picked.value) account.value = canUse(picked.value) ? picked.value : null
  // Nobody chose the model set up with us: it was taken as no sign-in could be used, and goes as soon as one can.
  else if (!canUse(account.value) || (account.value === 'host' && last.value !== 'host')) account.value = bestOf(now, last.value)?.id ?? null
  // Read only once the user was past that: it stands on the page from now on.
  if (step.value === 'what') picked.value ??= account.value
})
/** The user chose it. The model set up with us is also taken by itself: then it is not the one to begin with from now on. */
const named = ref(false)
function pickAccount(id: string) { account.value = picked.value = id; named.value = true }
const using = computed(() => { const one = accounts.value.find((each) => each.id === account.value); return one && accounts.value.length > 1 ? accountName(one, words) : '' })
const title = computed(() => (step.value === 'who' ? t('kinds.who.title') : step.value === 'what' ? t('kinds.what.title') : t(state.value === 'signin' ? 'kinds.bring.signinTitle' : 'kinds.bring.title')))
const failure = ref<unknown>(null)
const read = () => listKinds().then((view) => {
  rows.value = view.runtimes
  if (!rows.value.some((each) => each.name === chosen.value)) choose(view.default)
  // Sent here for one that cannot come after all: how it gets here is asked first.
  if (step.value !== 'who') take()
}, (error) => { failure.value = error })
void read()
const choose = (name: string) => { if (name !== chosen.value) { picked.value = null; named.value = false } chosen.value = name }
/** It had to be asked to come first: that was the second step then. */
const brought = ref(false)
/** With which sign-in is not settled: they are not read yet, or the one it was to be cannot be worked with now. The host would take the one used last, which nobody chose. */
const unsettled = computed(() => canCome(state.value) && Boolean(row.value && hasSignIns(row.value)) && (standing.value !== 'there' || ((accounts.value.length > 0 || picked.value !== null) && !canUse(account.value))))
function take() {
  // There is none to pick any more: seen here, and gone on with all the same.
  if (!accounts.value.length) picked.value = null
  if (unsettled.value && standing.value !== 'reading') return void (step.value = 'who')
  picked.value = account.value
  step.value = canCome(state.value) ? 'what' : 'bring'
  brought.value = step.value === 'bring'
  trouble.value = ''
  if (brought.value) void look()
}
/** Where the list had nothing of them either, how the kind stands is read with them. */
function reread() {
  again()
  if (!row.value!.accounts) void look()
}
const looking = ref(false)
/** Looked at anew by its name: the list may be half a minute old, and says nothing of how it is installed. Once it is there, on to what it comes for. */
async function look() {
  const name = row.value!.name
  looking.value = true
  // Signed in in a terminal: the host knows only once its program is asked.
  if (state.value === 'signin') {
    await askOwn(name)
    if (name === row.value!.name) again()
  }
  const read = await readKind(name).catch(() => null)
  looking.value = false
  if (!read) return
  rows.value = rows.value.map((each) => (each.name === name ? { ...each, ...read } : each))
  if (name === row.value!.name && step.value === 'bring' && canCome(state.value)) step.value = 'what'
}

const templates = ref<Pick<FamiliarTemplate, 'name' | 'label'>[]>([])
/** What it can be. Until the list is read, or when it cannot be, the one every familiar can be. */
const presets = computed(() => (templates.value.length ? templates.value : [{ name: 'general', label: '' }]))
void getTemplates().then((read) => { templates.value = read.templates.filter((each) => each.valid && each.name !== 'messenger') }, () => {})
const busy = ref<'fill' | 'pick' | 'make' | null>(null)
const trouble = ref('')
let gone = false
onBeforeUnmount(() => { gone = true })
/** One thing at a time; what went wrong is said beside the button until the next is tried. */
async function during<T>(what: 'fill' | 'pick' | 'make', does: () => Promise<T>): Promise<T | null> {
  busy.value = what
  trouble.value = ''
  try {
    return await does()
  } catch (error) {
    trouble.value = whyNot(error)
    return null
  } finally {
    busy.value = null
  }
}
function whyNot(error: unknown): string {
  const { code, said } = refusedWords(error, words, tt, te)
  if (code === 'host_directory' && hand?.workdir && form.workdir === hand.workdir) {
    // The one before had a folder of its own; that one is nobody else's.
    form.workdir = ''
    return t('kinds.what.ownFolder')
  }
  const reason = code === 'draft_failed' ? (error as { response?: { data?: { detail?: { reason?: string } } } }).response?.data?.detail?.reason : null
  return reason && te(`power.home.drafts.${reason}`) ? tt(`power.home.drafts.${reason}`) : said
}
async function pick() {
  const folder = await during('pick', () => pickDirectory(form.workdir.trim() || undefined))
  if (folder?.path) form.workdir = folder.path
}
async function fill() {
  const about = form.about.trim()
  const filled = await during('fill', () => draftFamiliar(about, form.workdir.trim()))
  if (!filled) return
  // One that cannot be chosen here is left as it was.
  Object.assign(form, { ...filled.draft, preset: presets.value.some((each) => each.name === filled.draft.preset) ? filled.draft.preset : form.preset })
  madeOf = about
}
const DUTY_MOST = 200
/** What the rest was filled in out of: all of that is in it. */
let madeOf = ''
/** For the user to send: under whatever they wrote to it meanwhile. */
const leave = (session: string, text: string) => { store.drafts[session] = [store.drafts[session], text].filter(Boolean).join('\n') }
/** Whether a familiar is at what it was told, where no answer came. It may be at something it was given in another window meanwhile. */
async function isAt(session: string, text: string): Promise<boolean> {
  const now = store.rowOf(session)?.commission
  if (!now || ['cancelled', 'failed'].includes(now.status)) return false
  // Where that cannot be asked either, it most likely is.
  return getCommissionDetail(now.id).then((all) => (all.user_text || all.dispatch_text || '').trim() === text, () => true)
}
async function make() {
  if (busy.value) return
  if (unsettled.value) return void (step.value = 'who')
  const { about, ...rest } = form
  // What it was said to be for is not lost where nobody had the rest filled in.
  const asked = { ...rest, name: form.name.trim(), workdir: form.workdir.trim(), duty: form.duty.trim() || (hand ? '' : about.trim().slice(0, DUTY_MOST)), runtime: row.value!.name, account: account.value ?? undefined, ...(account.value === 'host' && !named.value ? { account_unasked: true } : {}) }
  if (hand) store.handingOver.add(hand.session)
  const made = await during('make', async () => {
    const one = await makeFamiliar(asked)
    // It is here either way. What it did not get to hear waits in its input: it was refused, or no answer came and it has nothing in hand.
    // (What was refused may be on record all the same, as stopped or failed.)
    const text = hand ? about.trim() : ''
    const heard = !text || await startCommission(one.session_id, text).then(() => true, (error) => (consoleErrorCode(error) ? false : null))
    // What found no room in what it is there for, or was said beside that, is not lost either: it waits there as well.
    const rest = hand || about.trim() === madeOf ? '' : about.trim()
    if (rest && rest !== asked.duty) leave(one.session_id, rest)
    await store.loadSessions()
    if (!(heard ?? await isAt(one.session_id, text))) leave(one.session_id, text)
    return one
  }).finally(() => { if (hand) store.handingOver.delete(hand.session) })
  if (!made) return
  settled = true
  // Not what was put there since, by another that could not go on.
  if (store.handing === hand) store.handing = null
  // Whoever left meanwhile is not fetched back; it is in the list on the left.
  if (!gone) void router.push({ name: 'AgencySession', params: { session: made.session_id } })
}
/** Given over by a page that was left before that was over, while this one stood open for the same: there is nothing left to give. It is in the list on the left. */
let settled = false
watch(() => store.handing, (now) => { if (hand && now !== hand && !settled) void router.replace({ name: 'Agency' }) })
function back() {
  trouble.value = ''
  if (step.value === 'who') void router.push({ name: 'Agency' })
  else step.value = 'who'
}
const say = computed(() => {
  if (step.value === 'what') return t(hand ? 'kinds.her.handing' : 'kinds.her.what')
  if (step.value === 'bring') return t(state.value === 'signin' ? 'kinds.her.signinHow' : isBroken(state.value) ? saidOfBroken(state.value) : 'kinds.her.bring')
  // Of the sign-ins only: any number may work with the model set up with us at once.
  const busy = accounts.value.find((each) => each.login !== 'host' && each.used_by.length)
  const free = bestOf(accounts.value, last.value)
  if (busy && free && free.login !== 'host' && !free.used_by.length) {
    // A long name (an address, mostly) does not go into what she says.
    const said = (each: KindAccount) => (each.login === 'own' ? t('kinds.her.first') : accountName(each, words))
    const who = busy.used_by[0]!.name
    return said(busy).length + who.length > 7 || said(free).length > 5 ? t('kinds.her.accountPlain') : t('kinds.her.account', { busy: strong(said(busy)), who: strong(who), free: strong(said(free)) })
  }
  if (isBroken(state.value)) return t(saidOfBroken(state.value))
  if (state.value === 'ready' || state.value === 'tripped') return t({ every_tool: 'kinds.her.ready', untried: 'kind.asks.untried.long' }[asksOf(row.value!.capabilities) as string] ?? 'kinds.her.reads')
  return t(`kinds.her.${state.value === 'coming' ? 'away' : state.value}`)
})
</script>

<style scoped>
.summon { position: relative; box-sizing: border-box; display: flex; flex-direction: column; height: 100%; padding: 36px 28px 0 40px; overflow: hidden auto; }
.summon__cols { display: grid; grid-template-columns: 382px 384px; column-gap: 44px; align-items: start; margin-block: 24px 32px; }
.summon__cols:has(.roster--row), .summon:is(.summon--what, .summon--bring) .summon__cols { margin-top: 56px; }
.summon:is(.summon--what, .summon--bring) .summon__cols { grid-template-columns: 500px 300px; column-gap: 32px; }
.summon__one { display: grid; justify-items: center; }
.summon__one h2 { margin: 14px 0 0; color: var(--nk-ink); font: var(--nk-fw-thin) var(--nk-fs-2xl)/1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .16em); }
.summon__one h2.is-latin { letter-spacing: var(--nk-type-page-title-track); }
.summon__one p { margin: 8px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .06em); }
.summon__one .nk-btn { margin-top: 26px; }
.summon__one .summon__trouble { max-width: 280px; margin-top: 14px; color: var(--nk-danger); text-align: center; line-height: 1.6; }
.summon__again { margin-inline-start: 14px; padding: 0; border: 0; background: none; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; cursor: pointer; }
.summon__again:hover { text-decoration: underline; text-underline-offset: 3px; }
.summon__failed { margin: 56px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.summon__her { position: absolute; right: 22px; bottom: 34px; --nk-guide-pet: 178px; --nk-guide-w: 240px; --nk-guide-font: var(--nk-fs-md); }
.summon__her[data-nk-compact] { position: static; order: 1; max-width: 810px; margin-top: 20px; }
.summon__her[data-nk-compact] + * { order: 2; }
</style>
