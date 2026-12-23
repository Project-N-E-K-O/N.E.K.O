<template>
  <div class="kpage" data-testid="kind-page">
    <template v-if="row">
      <button type="button" class="kpage__back" @click="router.back()"><NekoIcon :icon="iconChevLeft" :size="16" /><span>{{ t('kinds.who.title') }}</span></button>
      <section class="kpage__hero" :data-kind="row.name">
        <KindFigure :kind="row.name" :state="state" class="kpage__figure" />
        <div class="kpage__intro">
          <h1 :class="{ 'is-latin': kind.full }">{{ kind.full ?? t('kind.house') }}</h1>
          <p class="kpage__state" :class="`is-${toneOf(state)}`"><i class="nk-status-dot" />{{ why }}<span>{{ t(`kinds.about.${aboutOf(row.name)}`) }}</span></p>
          <div class="kpage__can">
            <ul v-for="side in can" :key="side.title" :class="{ 'is-heed': side.heed }"><h2>{{ side.title }}</h2><li v-for="one in side.lines" :key="one.words"><NekoIcon :icon="one.icon" :size="15" /><span>{{ one.words }}</span></li></ul>
          </div>
          <div v-if="canCome(state)" class="kpage__go">
            <button type="button" class="nk-btn nk-btn--primary" data-testid="kind-summon" @click="router.push({ name: 'AgencySummon', query: { kind: row.name } })"><span>{{ t('kinds.page.summon') }}</span></button>
            <span v-if="row.default" class="kpage__default"><i class="nk-star" />{{ t('kinds.page.isDefault') }}</span>
            <button v-else type="button" class="nk-btn nk-btn--ghost"><span>{{ t('kinds.page.makeDefault') }}</span></button>
          </div>
        </div>
        <AgencyGuide class="kpage__her" :say="say" small="(max-width: 1320px)" />
      </section>
      <div class="kpage__cols">
        <div>
          <AccountList v-if="canCome(state) && accounts.length" :accounts="accounts" :more="row.accounts?.subscription === 'many' || !!row.accounts?.key" @add="adding = true" />
          <template v-else-if="!canCome(state)">
            <h2 class="kpage__title">{{ t(state === 'signin' ? 'kinds.bring.signinTitle' : 'kinds.bring.title') }}</h2>
            <BringIn :state="state" :need="row.min_version ?? ''" />
          </template>
        </div>
        <section class="kpage__where">
          <header><h2>{{ t('kinds.page.parts.installed') }}</h2></header>
          <dl class="nk-card">
            <div v-if="row.version"><dt>{{ t('kinds.page.version') }}</dt><dd class="nk-num">{{ row.version }}</dd></div>
            <div v-if="row.min_version && !canCome(state)"><dt>{{ t('kinds.page.needs') }}</dt><dd class="nk-num">{{ row.min_version }}</dd></div>
            <div v-if="row.sessions"><dt>{{ t('kinds.page.inUse') }}</dt><dd>{{ t('kinds.page.familiars', { count: row.sessions }) }}</dd></div>
            <div v-if="row.path" class="is-path"><dt>{{ t('kinds.page.path') }}</dt><dd :title="row.path">{{ row.path }}</dd></div>
            <div v-if="row.install_help"><dt>{{ t('kinds.page.help') }}</dt><dd><a :href="row.install_help" target="_blank" rel="noopener">{{ host(row.install_help) }}<NekoIcon :icon="iconExternal" :size="14" /></a></dd></div>
          </dl>
        </section>
      </div>
      <AddAccountDialog v-model="adding" />
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { iconChart, iconChat, iconChevLeft, iconExternal, iconImage, iconRepeat, iconShield } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import AgencyGuide from '../components/AgencyGuide.vue'
import KindFigure from '../components/KindFigure.vue'
import { kindOf } from '../kinds'
import BringIn from '../summon/BringIn.vue'
import { aboutOf } from '../summon/catalog'
import { canCome, stateOf, toneOf } from '../summon/kindRow'
import type { KindRow } from '../summon/kindRow'
import { useWords } from '../words'
import { useAccounts } from '../summon/accounts'
import AccountList from './AccountList.vue'
import AddAccountDialog from './AddAccountDialog.vue'

/** One kind: whether it is here, what it can and cannot do, the user's sign-ins in it, where its program is. */
const { t, has } = useWords()
const route = useRoute()
const router = useRouter()
const row = ref<KindRow | null>(null)
const adding = ref(false)
const accounts = useAccounts(computed(() => (row.value?.accounts ? row.value.name : null)))
void fetch('/console/runtimes').then((answer) => answer.json()).then((view) => { row.value = view.runtimes.find((each: KindRow) => each.name === route.params.kind) })
const kind = computed(() => kindOf(row.value!.name))
const state = computed(() => stateOf(row.value!))
const why = computed(() => (has(`kinds.why.${state.value}`) ? t(`kinds.why.${state.value}`, { need: row.value!.min_version ?? '' }) : t(`kinds.state.${state.value}`)))
const host = (url: string) => url.replace(/^https:\/\//, '').split('/')[0]!
const say = computed(() => (!canCome(state.value) ? t(['old', 'node', 'unread'].includes(state.value) ? 'kinds.her.old' : state.value === 'signin' ? 'kinds.her.signinHow' : 'kinds.her.bring') : accounts.value.length > 1 ? t('kinds.her.page') : t('kinds.her.ready')))
/** What it does well on one side, what the user should know before trusting it on the other. */
const can = computed(() => {
  const able = row.value!.capabilities as unknown as { asks_before: string; steer_mid_turn: boolean; usage: string; images: boolean; resume: boolean }
  const lines = [
    { icon: iconImage, words: t(able.images ? 'kinds.page.can.images' : 'kinds.page.can.noImages'), heed: !able.images },
    { icon: iconRepeat, words: t('kinds.page.can.resume'), heed: false, skip: !able.resume },
    { icon: iconShield, words: t(`kind.asks.${able.asks_before}.long`), heed: able.asks_before !== 'every_tool' },
    { icon: iconChat, words: t(able.steer_mid_turn ? 'kind.hears.now' : 'kinds.page.can.noSteer'), heed: !able.steer_mid_turn },
    { icon: iconChart, words: t(able.usage === 'none' ? 'kinds.page.can.noUsage' : `kind.usage.${able.usage}`), heed: able.usage !== 'full' },
  ].filter((line) => !line.skip)
  return [
    { title: t('kinds.page.can.yes'), heed: false, lines: lines.filter((line) => !line.heed) },
    { title: t('kinds.page.can.heed'), heed: true, lines: lines.filter((line) => line.heed) },
  ].filter((side) => side.lines.length)
})
</script>

<style scoped>
.kpage { box-sizing: border-box; height: 100%; padding: 8px 40px 40px; overflow: hidden auto; }
.kpage__back { display: inline-flex; align-items: center; gap: 6px; height: 34px; margin-inline-start: -8px; padding: 0 12px 0 6px; border: 0; border-radius: var(--nk-r-pill); background: none; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); cursor: pointer; }
.kpage__back:hover { background: var(--nk-primary-soft); color: var(--nk-ink); }
.kpage__hero { display: grid; grid-template-columns: 300px minmax(0, 1fr) 200px; column-gap: 36px; align-items: start; min-height: 268px; max-width: 1060px; margin-top: 10px; }
.kpage__figure { margin-top: 62px; }
.kpage__intro h1 { margin: 4px 0 0; color: var(--nk-ink); font: var(--nk-fw-thin) 42px/1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .16em); }
.kpage__intro h1.is-latin { letter-spacing: calc(var(--nk-ls) * .04em); }
.kpage__state { display: flex; align-items: center; gap: 12px; margin: 10px 0 0; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .06em); }
.kpage__state span { margin-inline-start: 8px; color: var(--nk-ink-2); }
.kpage__state .nk-status-dot { width: 8px; height: 8px; --d: var(--nk-dot-off); background: var(--d); box-shadow: 0 0 0 4px color-mix(in srgb, var(--d) 20%, transparent); }
.kpage__state.is-ok .nk-status-dot { --d: var(--nk-dot-ok); }
.kpage__state.is-warn .nk-status-dot { --d: var(--nk-dot-warn); }
.kpage__state.is-warn { color: var(--nk-warn); }
.kpage__can { display: flex; gap: 40px; margin-top: 20px; }
.kpage__can ul { display: grid; align-content: start; row-gap: 7px; margin: 0; padding: 0; list-style: none; }
.kpage__can h2 { margin: 0 0 3px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.kpage__can li { display: flex; align-items: center; gap: 9px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.kpage__can .is-heed li { color: var(--nk-warn); }
.kpage__go { display: flex; align-items: center; gap: 18px; margin-top: 22px; }
.kpage__default { display: inline-flex; align-items: center; gap: 8px; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .06em); }
.kpage__her { justify-self: end; --nk-guide-pet: 150px; --nk-guide-w: 200px; --nk-guide-font: var(--nk-fs-sm); }
.kpage__cols { display: grid; grid-template-columns: minmax(0, 1fr) 372px; column-gap: 36px; align-items: start; max-width: 1060px; margin-top: 34px; }
.kpage__title { display: flex; align-items: center; min-height: 34px; margin: 0 4px 12px; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.kpage__where header { display: flex; align-items: center; min-height: 34px; margin: 0 4px 12px; }
.kpage__where h2 { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.kpage__where dl { display: grid; grid-template-columns: minmax(0, 1fr); row-gap: 14px; margin: 0; padding: 20px 24px; }
.kpage__where dl > div { display: flex; align-items: baseline; justify-content: space-between; gap: 16px; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.kpage__where dt { flex: none; color: var(--nk-ink-2); }
.kpage__where dd { min-width: 0; margin: 0; color: var(--nk-ink); }
.kpage__where .is-path dd { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; direction: rtl; text-align: end; font: 400 12px/1.5 var(--nk-font-mono); letter-spacing: 0; unicode-bidi: plaintext; }
.kpage__where a { display: inline-flex; align-items: center; gap: 6px; color: var(--nk-primary-ink); text-decoration: none; }
.kpage__where a:hover { text-decoration: underline; text-underline-offset: 3px; }
</style>
