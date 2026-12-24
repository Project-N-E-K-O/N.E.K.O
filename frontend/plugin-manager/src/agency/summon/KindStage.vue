<template>
  <!-- The one that is looked at: large, on its cushion, and what to know of it before it is asked to come. -->
  <section class="stage" :data-kind="row.name" :data-state="state">
    <KindFigure :kind="row.name" :state="state" />
    <h2 class="stage__name" :class="{ 'is-latin': kind.full }">{{ kind.full ?? t('kind.house') }}</h2>
    <p class="stage__about">{{ t(`kinds.about.${aboutOf(row.name)}`) }}<button type="button" class="stage__more" data-testid="summon-more-about" @click="emit('more')"><span>{{ t('kinds.who.more') }}</span><NekoIcon :icon="iconChevRight" :size="13" /></button></p>
    <ul class="stage__can"><li v-for="one in abilitiesOf(row.capabilities, words)" :key="one.words" :class="{ 'is-heed': one.heed }"><NekoIcon :icon="one.icon" :size="15" /><span>{{ one.words }}</span></li></ul>
    <AccountPick v-if="(accounts.length > 1 || none || unpicked) && canCome(state)" class="stage__accounts" :accounts="accounts" :model-value="account" @update:model-value="emit('update:account', $event)" />
    <!-- Also beside those that were read before: they may not be how it is now. -->
    <p v-if="standing === 'failed' && canCome(state)" class="stage__unread" role="status" data-testid="accounts-unread">{{ t('kinds.account.unread') }}<button type="button" class="stage__more" @click="emit('again')">{{ t('turn.readAgain') }}</button></p>
    <div class="stage__foot">
      <span class="stage__state" :class="`stage__state--${toneOf(state)}`"><i class="nk-status-dot" /><span>{{ stateWords(state, words) }}<small v-if="why">{{ why }}</small></span></span>
      <button type="button" class="nk-btn nk-btn--primary" :disabled="none || unpicked || (standing !== 'there' && canCome(state))" data-testid="summon-take" @click="emit('take')"><span>{{ t(`kinds.who.go.${go}`) }}</span></button>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { iconChevRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import KindFigure from '../components/KindFigure.vue'
import { kindOf } from '../kinds'
import { useWords } from '../words'
import AccountPick from './AccountPick.vue'
import { aboutOf } from './catalog'
import { abilitiesOf, canCome, stateOf, stateWords, toneOf, whyWords } from './kindRow'
import { usable } from './accounts'
import type { KindAccount } from './accounts'
import type { KindRow } from './kindRow'

const props = defineProps<{ row: KindRow; accounts: readonly KindAccount[]; account: string | null; standing: 'reading' | 'there' | 'failed' }>()
const emit = defineEmits<{ take: []; more: []; again: []; 'update:account': [id: string] }>()
const words = useWords()
const { t } = words
const kind = computed(() => kindOf(props.row.name))
const state = computed(() => stateOf(props.row))
/** Not one of its sign-ins can be worked with now: which, and until when, stands above. */
const none = computed(() => props.accounts.length > 0 && !props.accounts.some(usable) && canCome(state.value))
/** The one that was picked cannot be worked with any more: which other, the user says. */
const unpicked = computed(() => props.accounts.length > 0 && !props.account && canCome(state.value))
const why = computed(() => whyWords(props.row, words))
const go = computed(() => (canCome(state.value) ? 'take' : state.value === 'away' || state.value === 'coming' ? 'bring' : state.value === 'signin' ? 'signin' : 'look'))
</script>

<style scoped>
.stage { display: grid; grid-template-columns: minmax(0, 1fr); justify-items: center; min-width: 0; }
.stage__name { margin: 14px 0 0; color: var(--nk-ink); font: var(--nk-fw-thin) var(--nk-fs-2xl)/1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .16em); text-indent: calc(var(--nk-ls) * .16em); text-align: center; }
.stage__name.is-latin { letter-spacing: var(--nk-type-page-title-track); text-indent: 0; }
.stage__about { margin: 6px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); }
.stage__more { display: inline-flex; align-items: center; gap: 2px; margin-inline-start: 14px; padding: 0; border: 0; background: none; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; cursor: pointer; }
.stage__more:hover { text-decoration: underline; text-underline-offset: 3px; }
.stage__can { display: grid; row-gap: 7px; justify-items: start; margin: 16px 0 0; padding: 0; list-style: none; }
.stage__can li { display: flex; align-items: center; gap: 9px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.stage__can li.is-heed { color: var(--nk-warn); }
.stage__accounts { margin-top: 18px; }
.stage__unread { margin: 18px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.stage__foot { display: flex; align-items: center; gap: 16px; width: 100%; margin-top: 20px; }
.stage__state { display: inline-flex; align-items: center; gap: 12px; min-width: 0; padding-inline-start: 6px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .06em); }
.stage__state small { display: block; margin-top: 3px; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.stage__state .nk-status-dot { flex: none; width: 8px; height: 8px; --d: var(--nk-dot-off); background: var(--d); box-shadow: 0 0 0 4px color-mix(in srgb, var(--d) 20%, transparent); }
.stage__state--ok .nk-status-dot { --d: var(--nk-dot-ok); }
.stage__state--warn .nk-status-dot { --d: var(--nk-dot-warn); }
.stage__state--warn { color: var(--nk-warn); }
.stage__foot .nk-btn { flex: none; margin-inline-start: auto; }
</style>
