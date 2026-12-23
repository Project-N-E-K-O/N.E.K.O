<template>
  <div class="summon" :class="`summon--${step}`" data-testid="summon">
    <SummonHead :title="title" :note="t('kinds.who.step', { n: step === 'who' ? 1 : step === 'what' && brought ? 3 : 2 })" @back="back" />
    <div v-if="row" class="summon__cols">
      <KindRoster v-if="step === 'who'" :rows="rows" :model-value="chosen" @update:model-value="choose" @take="take" />
      <FamiliarForm v-else-if="step === 'what'" v-model="form" class="summon__form" />
      <BringIn v-else :row="row" class="summon__form" @act="act" />
      <KindStage v-if="step === 'who'" :key="row.name" :row="row" :accounts="accounts" :account="account" @update:account="account = $event" @take="take" />
      <section v-else class="summon__one">
        <KindFigure :kind="row.name" :state="state" />
        <h2 :class="{ 'is-latin': kind.full }">{{ kind.full ?? t('kind.house') }}</h2>
        <p v-if="step === 'what' && using">{{ t('kinds.what.using', { account: using }) }}</p>
        <p v-else>{{ t(`kinds.about.${aboutOf(row.name)}`) }}</p>
        <button v-if="step === 'what'" type="button" class="nk-btn nk-btn--primary" :disabled="!form.name.trim()" data-testid="summon-make"><span>{{ t('kinds.what.summon') }}</span></button>
      </section>
    </div>
    <AgencyGuide v-if="row" class="summon__her" :say="say" small="(max-width: 1380px), (max-height: 700px)" />
  </div>
</template>

<script setup lang="ts">
import './catalog'
import { computed, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AgencyGuide from '../components/AgencyGuide.vue'
import KindFigure from '../components/KindFigure.vue'
import { kindOf } from '../kinds'
import { useWords } from '../words'
import { accountName, bestOf, useAccounts } from './accounts'
import type { KindAccount } from './accounts'
import BringIn from './BringIn.vue'
import { aboutOf } from './catalog'
import FamiliarForm from './FamiliarForm.vue'
import KindRoster from './KindRoster.vue'
import KindStage from './KindStage.vue'
import { canCome, isBroken, saidOfBroken, stateOf } from './kindRow'
import type { KindRow } from './kindRow'
import SummonHead from './SummonHead.vue'

/** Who comes, what for, and, for one that was never here, how it gets here: one thing on the screen at a time. */
const words = useWords()
const { t } = words
const route = useRoute()
const router = useRouter()
const rows = ref<KindRow[]>([])
const chosen = ref(String(route.query.kind ?? ''))
const account = ref<string | null>(null)
const step = ref<'who' | 'what' | 'bring'>((route.query.step as 'what') ?? 'who')
const form = reactive({ about: '', name: '', workdir: '', duty: '' })
const row = computed(() => rows.value.find((each) => each.name === chosen.value) ?? rows.value[0])
const kind = computed(() => kindOf(row.value?.name ?? 'builtin'))
const state = computed(() => (row.value ? stateOf(row.value) : 'house'))
const { accounts, last } = useAccounts(computed(() => (row.value?.accounts ? row.value.name : null)))
watch(accounts, (now) => { account.value = bestOf(now, last.value)?.id ?? null })
const using = computed(() => { const one = accounts.value.find((each) => each.id === account.value); return one && accounts.value.length > 1 ? accountName(one, words) : '' })
const title = computed(() => (step.value === 'who' ? t('kinds.who.title') : step.value === 'what' ? t('kinds.what.title') : t(state.value === 'signin' ? 'kinds.bring.signinTitle' : 'kinds.bring.title')))
void fetch('/console/runtimes').then((answer) => answer.json()).then((view) => {
  rows.value = view.runtimes
  choose(chosen.value || view.runtimes[0].name)
})
const choose = (name: string) => { chosen.value = name }
/** It had to be asked to come first: that was the second step then. */
const brought = ref(step.value === 'bring')
function take() {
  step.value = canCome(state.value) ? 'what' : 'bring'
  brought.value = step.value === 'bring'
}
/** Looked at anew by its name: the list may be half a minute old. Once it is there, on to what it comes for. */
async function act(what: string) {
  const name = row.value?.name
  if (what !== 'check' || !name) return
  const read = await fetch(`/console/runtimes/${encodeURIComponent(name)}`).then((answer) => (answer.ok ? answer.json() : null)).catch(() => null)
  if (!read || name !== row.value?.name || step.value !== 'bring') return
  rows.value = rows.value.map((each) => (each.name === name ? { ...each, ...read.runtime } : each))
  if (canCome(state.value)) step.value = 'what'
}
function back() {
  if (step.value === 'who') void router.push({ name: 'Agency' })
  else step.value = 'who'
}
const say = computed(() => {
  if (step.value === 'what') return t('kinds.her.what')
  if (step.value === 'bring') return t(state.value === 'signin' ? 'kinds.her.signinHow' : isBroken(state.value) ? saidOfBroken(state.value) : 'kinds.her.bring')
  const busy = accounts.value.find((each) => each.used_by.length)
  const free = bestOf(accounts.value, last.value)
  if (busy && free && !free.used_by.length) {
    // A long name (an address, mostly) does not go into what she says.
    const said = (each: KindAccount) => (each.login === 'own' ? t('kinds.her.first') : accountName(each, words))
    const who = busy.used_by[0]!.name
    return said(busy).length + who.length > 7 || said(free).length > 5 ? t('kinds.her.accountPlain') : t('kinds.her.account', { busy: said(busy), who, free: said(free) })
  }
  if (isBroken(state.value)) return t(saidOfBroken(state.value))
  if (state.value === 'ready') return t(row.value!.capabilities.asks_before === 'every_tool' ? 'kinds.her.ready' : 'kinds.her.reads')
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
.summon__her { position: absolute; right: 22px; bottom: 34px; --nk-guide-pet: 178px; --nk-guide-w: 240px; --nk-guide-font: var(--nk-fs-md); }
.summon__her[data-nk-compact] { position: static; order: 1; max-width: 810px; margin-top: 20px; }
.summon__her[data-nk-compact] + * { order: 2; }
</style>
