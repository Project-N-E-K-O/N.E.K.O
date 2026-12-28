<template>
  <div class="kpage" :class="`kpage--${place}`" data-nk-hover-tab data-testid="kind-page">
    <template v-if="row">
      <slot name="crumb"><button type="button" class="kpage__back" @click="router.push({ name: 'AgencySummon', query: { ...route.query, kind: row.name } })"><NekoIcon :icon="iconChevLeft" :size="16" /><span>{{ t('kinds.who.title') }}</span></button></slot>
      <section class="kpage__hero" :data-kind="row.name">
        <KindFigure :kind="row.name" :state="state" class="kpage__figure" />
        <div class="kpage__intro">
          <h1 :class="{ 'is-latin': maker.full, 'is-long': name.length > 12 }">{{ name }}</h1>
          <p class="kpage__state" :class="`is-${toneOf(state)}`"><i class="nk-status-dot" />{{ stateWords(state, words) }}<span>{{ whyWords(row, words) || t(`kinds.about.${aboutOf(row.name)}`) }}</span></p>
          <div class="kpage__can">
            <section v-for="side in can" :key="side.title" :class="{ 'is-heed': side.heed }"><h2>{{ side.title }}</h2><ul><li v-for="one in side.lines" :key="one.words"><NekoIcon :icon="one.icon" :size="15" /><span>{{ one.words }}</span></li></ul></section>
          </div>
          <div v-if="canCome(state)" class="kpage__go">
            <button type="button" class="nk-btn" :class="signsIn ? 'nk-btn--secondary' : 'nk-btn--primary'" data-testid="kind-summon" @click="emit('summon', row.name)"><span>{{ t('kinds.page.summon') }}</span></button>
            <span v-if="row.default" class="kpage__default"><i class="nk-star" />{{ t('kinds.page.isDefault') }}</span>
            <button v-else type="button" class="nk-btn nk-btn--ghost" :disabled="choosing" data-testid="kind-default" @click="makeDefault"><span>{{ t('kinds.page.makeDefault') }}</span></button>
          </div>
        </div>
        <section v-if="facts.length" class="kpage__where">
          <h2>{{ t('kinds.page.parts.installed') }}</h2>
          <dl class="nk-card">
            <div v-for="fact in facts" :key="fact.id" :data-fact="fact.id">
              <dt>{{ fact.name }}</dt>
              <dd v-if="fact.href"><a :href="fact.href" target="_blank" rel="noopener noreferrer" @click="handleExternalLinkClick($event, fact.href)">{{ fact.value }}<NekoIcon :icon="iconExternal" :size="14" /></a></dd>
              <dd v-else :title="fact.id === 'path' ? fact.value : undefined">{{ fact.value }}</dd>
            </div>
          </dl>
          <DshRemove v-if="row.name === 'dsh' && row.installed" :row="row" @gone="look" />
          <ManagedKind v-else-if="row.managed || row.installation?.install?.adapter" :key="`${row.name} ${row.version} ${row.installation?.install?.adapter} ${row.installation?.install?.update}`" :row="row" :name="name" @changed="look" />
        </section>
      </section>
      <div class="kpage__low">
        <div>
          <template v-if="!canCome(state) || signsIn">
            <h2 class="kpage__title">{{ t(state === 'signin' || signsIn ? 'kinds.bring.signinTitle' : 'kinds.bring.title') }}</h2>
            <!-- Another one once it is there to be signed in to: nothing is left to be fetched then. -->
            <BringIn :key="`${row.name} ${state === 'signin' || signsIn}`" :row="row" :looking="looking" :signin="signsIn" @look="look" />
          </template>
          <!-- Also where none of them holds: another may be signed in to again, or given a key. -->
          <AccountList v-if="row.accounts && (canCome(state) || state === 'signin') && accounts.length" class="kpage__accounts" :accounts="accounts" :ways="row.accounts" :asking="asking" :waiting="waiting" @add="desk!.start('add')" @act="act" />
          <p v-if="standing === 'failed' && (canCome(state) || state === 'signin')" class="kpage__unread" role="status" data-testid="accounts-unread">{{ t('kinds.account.unread') }}<button type="button" @click="again">{{ t('turn.readAgain') }}</button></p>
        </div>
        <AgencyGuide class="kpage__her" :say="say" small="(max-width: 1240px), (max-height: 700px)" />
      </div>
      <AccountDesk v-if="row.accounts" ref="desk" :key="row.name" :kind="row.name" :ways="row.accounts" :accounts="accounts" @changed="changed" @stale="stale" />
    </template>
    <p v-else-if="failure" class="kpage__failed" role="status">{{ describeConsoleError(failure, tt, te) }}<button type="button" :disabled="looking" data-testid="kind-again" @click="look">{{ t('turn.readAgain') }}</button></p>
  </div>
</template>

<script setup lang="ts">
import '../summon/catalog'
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { iconChart, iconChat, iconChevLeft, iconExternal, iconImage, iconRepeat, iconShield } from 'virtual:neko-icons'
import { handleExternalLinkClick } from '@/utils/openExternal'
import { setDefaultRuntime } from '@/api/console'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { describeConsoleError } from '@/components/power/powerFormat'
import AgencyGuide from '../components/AgencyGuide.vue'
import KindFigure from '../components/KindFigure.vue'
import { kindOf } from '../kinds'
import { hostAmiss, useAccounts } from '../summon/accounts'
import type { KindAccount } from '../summon/accounts'
import BringIn from '../summon/BringIn.vue'
import { aboutOf } from '../summon/catalog'
import { askOwn, checkAccount, listKinds, readKind, removeAccount } from '../summon/client'
import { asksOf, canCome, hasSignIns, isBroken, saidOfBroken, stateOf, stateWords, toneOf, whyWords } from '../summon/kindRow'
import type { KindRow } from '../summon/kindRow'
import { refusedWords } from '../summon/refused'
import { useWords } from '../words'
import AccountDesk from './AccountDesk.vue'
import AccountList from './AccountList.vue'
import DshRemove from './DshRemove.vue'
import ManagedKind from './ManagedKind.vue'
import { WAITS_MS } from './waits'

/**
 * One kind: whether it is here, what it can and cannot do, the user's sign-ins in it, where its program is.
 * It stands in two windows, the agency's and the console's (`place`): the same page, each with its own way back.
 */
const props = withDefaults(defineProps<{ kind: string; place?: 'agency' | 'console' }>(), { place: 'agency' })
/** `accounts`: how many sign-ins there are, or what they are called, changed here. */
const emit = defineEmits<{ summon: [kind: string]; accounts: [] }>()
const words = useWords()
const { t, n } = words
const { t: tt, te } = useI18n()
const route = useRoute()
const router = useRouter()
const row = ref<KindRow | null>(null)
const failure = ref<unknown>(null)
const looking = ref(false)
/** Sent here to sign in to it, by somebody it stopped who cannot tell whether that is what it needs. Until it was looked at once more. */
const sent = ref(route.query.signin === '1')
const signsIn = computed(() => sent.value && !!row.value?.installation?.sign_in && canCome(stateOf(row.value)))
/** The list has all of it but where its program is, which is asked for by its name; the one of the house has no program. */
async function look() {
  const name = props.kind
  looking.value = true
  try {
    // Signed in in a terminal: the host knows only once its program is asked.
    if (row.value && (signsIn.value || stateOf(row.value) === 'signin')) await askOwn(name).then((own) => { if (own && name === props.kind) take(own) })
    const [list, one] = await Promise.all([listKinds(), name === 'builtin' ? null : readKind(name)])
    if (name !== props.kind) return
    const found = list.runtimes.find((each) => each.name === name)
    if (row.value) sent.value = false
    row.value = found ? { ...found, ...one } : null
    failure.value = null
  } catch (error) {
    if (name === props.kind) failure.value = error
  } finally {
    looking.value = false
  }
}
watch(() => props.kind, () => { row.value = null; void look() }, { immediate: true })
const choosing = ref(false)
async function makeDefault() {
  choosing.value = true
  try {
    const list = await setDefaultRuntime(row.value!.name)
    if (row.value) row.value = { ...row.value, default: list.default === row.value.name }
  } catch (error) {
    ElMessage.error(describeConsoleError(error, tt, te))
  } finally {
    choosing.value = false
  }
}
const maker = computed(() => kindOf(row.value!.name))
const name = computed(() => maker.value.full ?? t('kind.house'))
const state = computed(() => stateOf(row.value!))
const { accounts, standing, take, again } = useAccounts(computed(() => (row.value && hasSignIns(row.value) ? row.value.name : null)))
const desk = ref<InstanceType<typeof AccountDesk> | null>(null)
const asking = reactive(new Set<string>())
/** Those that cannot be changed before a program that reads what was said with them has ended. */
const waiting = reactive(new Set<string>())
const refused = (error: unknown) => ElMessage.error(refusedWords(error, words, tt, te).said)
function changed(now: KindAccount[] | KindAccount) {
  take(now)
  emit('accounts')
}
function stale() {
  again()
  emit('accounts')
}
/** Whether it can come goes by its accounts: once one holds where none did, or none where one did, it is read anew. What is on the page stays until then. */
let restated = 0
watch(accounts, async (all) => {
  // (The model set up with us that cannot be used just now is none that holds.)
  const now = all.filter((each) => !hostAmiss(each))
  // What was asked for before the accounts changed once more says nothing of them.
  const mine = ++restated
  const name = props.kind
  if (!row.value || !now.length) return
  const lost = now.every((each) => each.state === 'needs_login' || each.state === 'refused')
  // (Nothing of them in what was read of the kind: they could not be read then.)
  if (row.value.accounts && (state.value === 'signin' ? !now.some((each) => each.state === 'ok' || each.state === 'unknown') : !lost)) return
  const one = await readKind(name).catch(() => null)
  if (one && mine === restated && name === props.kind && row.value) row.value = { ...row.value, ...one }
})
/** Its program is asked who is signed in: seconds, and nothing is used up. `quiet`: nobody pressed anything, so nothing is said when it does not know. */
async function check(id: string, quiet = false) {
  const name = props.kind
  if (asking.has(id)) return
  asking.add(id)
  try {
    const { account } = await checkAccount(name, id)
    if (name !== props.kind) return
    changed(account)
    if (!quiet && account.state === 'unknown') ElMessage.info(t('kinds.page.unasked'))
  } catch (error) {
    if (!quiet && name === props.kind) refused(error)
  } finally {
    asking.delete(id)
  }
}
const held = new Set<string>()
async function act(what: string, account: KindAccount) {
  if (what === 'check') return check(account.id)
  if (what === 'key' || what === 'rename') return desk.value!.start(what, account)
  // One that was not taken has nothing left to lose.
  if (what === 'remove' && account.state !== 'refused') return desk.value!.start('remove', account)
  if (held.has(account.id)) return
  held.add(account.id)
  const lasts = setTimeout(() => waiting.add(account.id), WAITS_MS)
  try {
    if (what === 'remove') changed((await removeAccount(props.kind, account.id)).accounts)
    else await desk.value!.signIn(account)
  } catch (error) {
    refused(error)
  } finally {
    clearTimeout(lasts)
    held.delete(account.id)
    waiting.delete(account.id)
  }
}
// The sign-in that was there before us is asked about once, as its page is opened, or once its program is here: until then nobody knows whether it holds.
const known = new Set<string>()
watch([accounts, () => Boolean(row.value && canCome(stateOf(row.value)))], ([now, can]) => {
  const own = now.find((each) => each.login === 'own')
  if (!can || own?.state !== 'unknown' || !own.can.check || known.has(props.kind)) return
  known.add(props.kind)
  void check(own.id, true)
})
const facts = computed(() => {
  const { version, sessions, installation, problem } = row.value!
  const help = installation?.install_help
  const all = [
    // Told only where it could be either.
    { id: 'by', name: t('kinds.fetch.by'), value: row.value!.installed && row.value!.installable ? t(row.value!.managed ? (installation?.install?.adapter ? 'kinds.fetch.byDesktop' : 'kinds.fetch.ours') : 'kinds.fetch.yours') : '' },
    { id: 'version', name: t('kinds.page.version'), value: version ?? problem?.have },
    { id: 'needs', name: t('kinds.page.needs'), value: problem?.need },
    { id: 'use', name: t('kinds.page.inUse'), value: sessions ? n('kinds.page.familiars', sessions) : '' },
    { id: 'path', name: t('kinds.page.path'), value: installation?.path },
    { id: 'help', name: t('kinds.page.help'), value: help?.replace(/^https:\/\//, '').split('/')[0], href: help },
  ]
  return all.flatMap((fact) => (fact.value ? [{ ...fact, value: fact.value }] : []))
})
const say = computed(() => (!canCome(state.value) || signsIn.value ? t(state.value === 'signin' || signsIn.value ? 'kinds.her.signinHow' : isBroken(state.value) ? saidOfBroken(state.value) : 'kinds.her.bring') : accounts.value.some((each) => each.quota) ? t('kinds.her.page') : t('kinds.her.ready')))
/** What it is like on one side, what the user should know before trusting it on the other: the same few that are a warning when it is summoned. */
const can = computed(() => {
  const able = row.value!.capabilities as KindRow['capabilities'] & { images: boolean; resume: boolean }
  const lines = [
    { icon: iconImage, words: t(able.images ? 'kinds.page.can.images' : 'kinds.page.can.noImages'), heed: false },
    ...(able.resume ? [{ icon: iconRepeat, words: t('kinds.page.can.resume'), heed: false }] : []),
    { icon: iconShield, words: t(`kind.asks.${asksOf(able)}.long`), heed: asksOf(able) !== 'every_tool' },
    { icon: iconChat, words: t(able.steer_mid_turn ? 'kind.hears.now' : 'kind.hears.later'), heed: false },
    { icon: iconChart, words: t(`kind.usage.${able.usage}`), heed: able.usage === 'none' },
  ]
  return [
    { title: t('kinds.page.parts.can'), heed: false, lines: lines.filter((line) => !line.heed) },
    { title: t('kinds.page.can.heed'), heed: true, lines: lines.filter((line) => line.heed) },
  ].filter((side) => side.lines.length)
})
</script>

<style scoped>
.kpage { box-sizing: border-box; display: flex; flex-direction: column; width: 100%; }
.kpage--agency { height: 100%; padding: 8px 40px 0; overflow: hidden auto; }
.kpage--console { --fig: .9; max-width: var(--console-stage-w); min-height: calc(100vh - 92px); margin: 0 auto; padding: var(--nk-s-6) var(--console-gutter) 0; }
.kpage__back { flex: none; display: inline-flex; align-items: center; align-self: flex-start; gap: 6px; height: 34px; margin-inline-start: -8px; padding: 0 12px 0 6px; border: 0; border-radius: var(--nk-r-pill); background: none; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); cursor: pointer; }
.kpage__back:hover { background: var(--nk-primary-soft); color: var(--nk-ink); }
.kpage__hero { flex: none; display: grid; grid-template-columns: auto minmax(0, 1fr) 320px; column-gap: 32px; align-items: start; min-height: 268px; max-width: 1060px; margin-top: 10px; }
.kpage__figure { margin-top: 62px; }
.kpage__intro h1 { margin: 4px 0 0; color: var(--nk-ink); font: var(--nk-fw-thin) 42px/1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .16em); }
.kpage__intro h1.is-latin { letter-spacing: calc(var(--nk-ls) * .04em); white-space: nowrap; }
.kpage__intro h1.is-long { padding-top: 14px; font-size: var(--nk-fs-2xl); }
.kpage__state { display: flex; align-items: center; gap: 12px; margin: 10px 0 0; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .06em); white-space: nowrap; }
/* What is said beside how it stands gives way, as the lines below do. */
.kpage__state span { min-width: 0; margin-inline-start: 4px; overflow: hidden; text-overflow: ellipsis; color: var(--nk-ink-2); }
.kpage__state .nk-status-dot { flex: none; width: 8px; height: 8px; --d: var(--nk-dot-off); background: var(--d); box-shadow: 0 0 0 4px color-mix(in srgb, var(--d) 20%, transparent); }
.kpage__state.is-ok .nk-status-dot { --d: var(--nk-dot-ok); }
.kpage__state.is-warn .nk-status-dot { --d: var(--nk-dot-warn); }
.kpage__state.is-warn, .kpage__state.is-warn span { color: var(--nk-warn); }
/* What is to be heeded is read whole: where the two do not fit side by side, it goes under the other. Too long for the page all the same, a line ends in an ellipsis and scrolls while it is pointed at (neko-ui.js). */
.kpage__can { display: flex; flex-wrap: wrap; gap: 16px 32px; margin-top: 20px; }
.kpage__can section { min-width: 0; max-width: 100%; }
.kpage__can ul { display: grid; grid-template-columns: minmax(0, max-content); align-content: start; row-gap: 7px; margin: 0; padding: 0; list-style: none; }
.kpage__can h2 { margin: 0 0 10px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.kpage__can li { display: flex; align-items: center; gap: 9px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.kpage__can li .nk-icon { flex: none; }
.kpage__can li span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kpage__can .is-heed li { color: var(--nk-warn); }
.kpage__go { display: flex; align-items: center; gap: 18px; margin-top: 22px; }
.kpage__failed { margin: 56px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.kpage__default { display: inline-flex; align-items: center; gap: 8px; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .06em); }
.kpage__where { margin-top: 4px; }
.kpage__where h2, .kpage__title { display: flex; align-items: center; min-height: 34px; margin: 0 4px 10px; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.kpage__where dl { display: grid; grid-template-columns: minmax(0, 1fr); row-gap: 14px; margin: 0; padding: 18px 22px; }
.kpage__where dl > div { display: flex; align-items: baseline; justify-content: space-between; gap: 16px; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.kpage__where dt { flex: none; color: var(--nk-ink-2); }
.kpage__where dd { min-width: 0; margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font-variant-numeric: tabular-nums; -webkit-user-select: text; user-select: text; }
.kpage__where [data-fact="path"] dd { font: 400 12px/1.5 var(--nk-font-mono); letter-spacing: 0; }
.kpage__where a { display: inline-flex; align-items: center; gap: 6px; color: var(--nk-primary-ink); text-decoration: none; }
.kpage__where a:hover { text-decoration: underline; text-underline-offset: 3px; }
.kpage__low { flex: 1 0 auto; display: grid; grid-template-columns: minmax(0, 652px) minmax(0, 1fr); column-gap: 32px; margin-top: 28px; }
.kpage__low > div { padding-bottom: 40px; }
.bring + .kpage__accounts { margin-top: 36px; }
.kpage__unread { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.kpage__accounts + .kpage__unread, .bring + .kpage__unread { margin-top: 18px; }
.kpage__unread button, .kpage__failed button { margin-inline-start: 14px; padding: 0; border: 0; background: none; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; cursor: pointer; }
.kpage__unread button:hover, .kpage__failed button:hover { text-decoration: underline; text-underline-offset: 3px; }
/* In the corner she stands in on every page of the agency, whatever is scrolled. */
.kpage__her { position: sticky; bottom: 34px; align-self: end; justify-self: end; margin-inline-end: -18px; --nk-guide-pet: 178px; --nk-guide-w: 240px; --nk-guide-font: var(--nk-fs-md); }
.kpage--console .kpage__her { margin-inline-end: 0; }
@media (max-width: 1240px), (max-height: 700px) {
  .kpage__low { grid-template-columns: minmax(0, 1fr); }
  .kpage__her { position: static; order: -1; justify-self: stretch; margin: 0 0 16px; }
}
@media (max-width: 1240px) {
  .kpage__hero { --fig: .75; grid-template-columns: auto minmax(0, 1fr); }
  .kpage__where { grid-column: 1 / -1; margin-top: 24px; }
  .kpage__where dl { grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 40px; }
}
</style>
