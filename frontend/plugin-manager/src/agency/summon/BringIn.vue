<template>
  <!-- How one that is not here yet comes: installed and signed in to by the user, in its own program. -->
  <ol class="bring">
    <li v-for="(step, at) in steps" :key="step.id" class="bring__step" :class="{ 'is-now': at === now, 'is-done': at < now }">
      <span class="bring__mark"><NekoIcon v-if="at < now" :icon="iconCheck" class="nk-icon--bold" /><i v-else class="nk-star" /></span>
      <div class="bring__text"><h3>{{ step.title }}</h3><p>{{ step.about }}</p></div>
      <button v-if="at === now" type="button" class="nk-btn nk-btn--primary" :data-testid="`bring-${step.id}`" @click="emit('act', step.id)"><NekoIcon v-if="step.icon" :icon="step.icon" :size="16" /><span>{{ step.does }}</span></button>
      <button v-else-if="step.id === 'check'" type="button" class="nk-btn nk-btn--secondary" data-testid="bring-check" @click="emit('act', step.id)"><span>{{ step.does }}</span></button>
    </li>
  </ol>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { iconCheck, iconExternal, iconTerminal } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useWords } from '../words'
import type { KindState } from './kindRow'

const props = defineProps<{ state: KindState; need?: string }>()
const emit = defineEmits<{ act: [step: string] }>()
const { t } = useWords()
const stale = computed(() => ['old', 'unread', 'node'].includes(props.state))
const steps = computed(() => [
  { id: 'install', title: t(stale.value ? 'kinds.bring.update' : 'kinds.bring.install'), about: props.state === 'node' ? t('kinds.bring.updateNode') : stale.value && props.need ? t('kinds.bring.updateHow', { need: props.need }) : t('kinds.bring.installHow'), does: t('kinds.bring.open'), icon: iconExternal },
  { id: 'signin', skip: stale.value, title: t('kinds.bring.signin'), about: t('kinds.bring.signinHow'), does: t('kinds.bring.openTerminal'), icon: iconTerminal },
  { id: 'check', title: t('kinds.bring.check'), about: t('kinds.bring.checkHow'), does: t('kinds.bring.look'), icon: null },
].filter((step) => !step.skip))
const now = computed(() => (props.state === 'signin' ? 1 : 0))
</script>

<style scoped>
.bring { position: relative; display: grid; row-gap: 14px; margin: 0; padding: 0; list-style: none; }
.bring__step { position: relative; display: grid; grid-template-columns: 34px minmax(0, 1fr) auto; align-items: center; column-gap: 20px; min-height: 92px; padding: 0 24px; border-radius: var(--nk-r-card); }
.bring__step.is-now { background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); }
/* The way from one to the next. */
.bring__step + .bring__step::before { content: ""; position: absolute; left: 40px; top: -44px; width: 1.5px; height: 60px; background: var(--nk-line); }
.bring__mark { position: relative; z-index: 1; display: grid; place-items: center; width: 34px; height: 34px; border-radius: 50%; background: var(--nk-surface-solid); box-shadow: inset 0 0 0 1.5px var(--nk-line-strong); color: var(--nk-ink-3); }
.bring__mark .nk-star { width: 14px; height: 14px; opacity: .55; }
.bring__mark .nk-icon { width: 16px; height: 16px; }
.is-now .bring__mark { background: var(--nk-lit); box-shadow: 0 0 0 5px var(--nk-primary-soft), var(--nk-lit-glow); color: var(--nk-on-lit); }
.is-now .bring__mark .nk-star { opacity: 1; }
.is-done .bring__mark { color: var(--nk-primary-ink); }
.bring__text h3 { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.bring__text p { margin: 5px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.bring__step:not(.is-now) h3 { color: var(--nk-ink-2); }
</style>
