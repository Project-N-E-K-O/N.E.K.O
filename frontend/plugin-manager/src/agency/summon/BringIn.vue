<template>
  <!-- How one that is not here yet comes: installed and signed in to by the user, in its own program. -->
  <ol class="bring">
    <li v-for="(step, at) in steps" :key="step.id" class="bring__step" :class="{ 'is-now': at === now, 'is-done': at < now }" :data-step="step.id">
      <span class="bring__mark"><NekoIcon v-if="at < now" :icon="iconCheck" class="nk-icon--bold" /><i v-else class="nk-star" /></span>
      <div class="bring__text">
        <h3>{{ step.title }}</h3>
        <p v-if="step.id === 'fetch' && fetching?.coming.value" class="bring__far" role="status"><LeftBar :left="fetching.part.value ?? 0" /><span class="nk-num">{{ step.about }}</span></p>
        <template v-else>
          <p v-if="step.note" class="bring__note" :data-testid="`bring-${step.id}-note`">{{ step.note }}</p>
          <p v-if="step.about">{{ step.about }}</p>
        </template>
        <!-- Their own is there and too old: that one can be updated as well. -->
        <button v-if="step.id === 'fetch' && stale && help && !fetching?.coming.value" type="button" class="bring__own" data-testid="bring-own" @click="openExternalUrl(help)">{{ t('kinds.fetch.own') }}</button>
        <code v-if="step.command && at === now" class="bring__command nk-selectable" :title="step.command">{{ step.command }}</code>
      </div>
      <button v-if="step.id === 'fetch' && fetching?.coming.value" type="button" class="nk-btn nk-btn--secondary" data-testid="bring-cancel" :disabled="fetching.stopping.value" @click="fetching.stop()"><span>{{ t('kinds.fetch.cancel') }}</span></button>
      <button v-else-if="at === now && step.does" type="button" class="nk-btn nk-btn--primary" :data-testid="`bring-${step.id}`" @click="go(step.id)"><NekoIcon :icon="step.icon" :size="16" /><span>{{ step.does }}</span></button>
      <button v-else-if="step.id === 'check'" type="button" class="nk-btn nk-btn--secondary" data-testid="bring-check" :disabled="looking" @click="emit('look')"><span>{{ step.does }}</span></button>
    </li>
  </ol>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconCheck, iconCopy, iconExternal, iconDownload, iconRefresh } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import LeftBar from '../components/LeftBar.vue'
import { openExternalUrl } from '@/utils/openExternal'
import { useCopied } from '../useCopied'
import { useWords } from '../words'
import { canFetch, isOurs, stateOf } from './kindRow'
import type { KindRow } from './kindRow'
import { useFetching } from './fetching'

/**
 * `row` as it is asked for by its name: with where its maker says how to install it, and the
 * command that signs in to it. That one is the user's own to run: their sign-in is not ours to touch.
 * One the host can fetch says how large it is and how far it is, whatever of it the user has that cannot be used;
 * one of another maker's is signed in to after that.
 */
const props = defineProps<{ row: KindRow; looking?: boolean; /** It is to be signed in to, though nothing is known against its sign-in. */ signin?: boolean }>()
const emit = defineEmits<{ look: [] }>()
const { t } = useWords()
const { t: tt } = useI18n()
const ours = isOurs(props.row)
const state = computed(() => stateOf(props.row))
const signing = computed(() => state.value === 'signin' || !!props.signin)
const fetching = canFetch(props.row) && !signing.value ? useFetching(props.row.name, () => emit('look')) : null
const need = computed(() => props.row.problem?.need)
const stale = computed(() => ['old', 'unread', 'node', 'broken'].includes(state.value))
const help = computed(() => props.row.installation?.install_help)
const signIn = computed(() => props.row.installation?.sign_in)
/** What there is on this computer of the desktop app of its maker; before it was asked for by itself, as the page was told it. */
const install = computed(() => fetching?.install.value ?? props.row.installation?.install)
/** That the desktop app has it, or why it is to be fetched whole though that has one, or had. Beside why it did not come, only that it is too old: nothing else there says so. */
const found = computed(() => {
  const { desktop } = install.value ?? {}
  if (!fetching) return ''
  if (desktop && !desktop.fits) return t('kinds.fetch.desktopOld', { version: desktop.version })
  if (fetching.failed.value) return ''
  if (desktop) return t('kinds.fetch.desktopHere', { version: desktop.version })
  return props.row.problem?.code === 'runtime_desktop_gone' ? t('kinds.fetch.desktopGone') : ''
})
/** Whoever is signed in to the app expects to be signed in here too. */
const apart = computed(() => (install.value?.desktop?.signs_in_apart && ((install.value.adapter && install.value.installed) || (fetching && install.value.desktop.fits)) ? t('kinds.fetch.desktopSignin') : ''))
const { copied, copy } = useCopied()
/** What is to be done is to look once more: nothing is known of it, or it is here and that was not seen. */
const again = computed(() => !!fetching && (fetching.lost.value || (fetching.here.value && !props.looking)))
const steps = computed(() => fetching ? [
  {
    id: 'fetch', title: t('kinds.bring.install'), note: found.value, about: fetching.about.value, icon: again.value ? iconRefresh : iconDownload, command: '',
    does: again.value ? t('turn.readAgain') : fetching.can.value ? tt(`power.runtime.dsh.${fetching.failed.value ? 'retry' : 'download'}`) : '',
  },
  { id: 'signin', skip: ours, title: t('kinds.bring.signin'), icon: iconCopy, does: '', command: '', note: apart.value, about: props.row.accounts?.host && !props.row.accounts.host.code ? t('kinds.fetch.signinOr') : apart.value ? '' : t('kinds.fetch.signin') },
].filter((step) => !step.skip) : [
  {
    id: 'install', note: '', title: t(stale.value ? 'kinds.bring.update' : 'kinds.bring.install'), icon: iconExternal, does: help.value ? t('kinds.bring.open') : '', command: '',
    about: props.row.managed ? t(install.value?.adapter ? 'kinds.fetch.byDesktop' : 'kinds.fetch.ours') : state.value === 'node' ? t('kinds.bring.updateNode') : stale.value && need.value ? t('kinds.bring.updateHow', { need: need.value }) : t('kinds.bring.installHow'),
  },
  {
    id: 'signin', skip: stale.value, note: apart.value, title: t('kinds.bring.signin'), icon: copied.value ? iconCheck : iconCopy, does: signIn.value ? t(copied.value ? 'kinds.bring.copied' : 'kinds.bring.copy') : '', command: signIn.value?.command ?? '',
    about: signIn.value?.then ? t('kinds.bring.signinThen', { then: signIn.value.then }) : t('kinds.bring.signinHow'),
  },
  { id: 'check', note: '', title: t('kinds.bring.check'), about: t('kinds.bring.checkHow'), does: t('kinds.bring.look'), icon: iconCheck, command: '' },
].filter((step) => !('skip' in step && step.skip)))
const now = computed(() => (signing.value ? 1 : 0))

function go(step: string) {
  if (step === 'fetch') return fetching!.start()
  if (step === 'install') return openExternalUrl(help.value!)
  return copy(signIn.value!.command)
}
</script>

<style scoped>
.bring { position: relative; display: grid; row-gap: 20px; margin: 0; padding: 0; list-style: none; }
.bring__step { position: relative; display: grid; grid-template-columns: 34px minmax(0, 1fr) auto; align-items: center; column-gap: 20px; min-height: 76px; padding: 0 4px; }
/* The way from one to the next. */
.bring__step + .bring__step::before { content: ""; position: absolute; left: 20.25px; top: -28px; width: 1.5px; height: 42px; background: var(--nk-line); }
.bring__mark { position: relative; z-index: 1; display: grid; place-items: center; width: 34px; height: 34px; border-radius: 50%; background: var(--nk-surface-solid); box-shadow: inset 0 0 0 1.5px var(--nk-line-strong); color: var(--nk-ink-3); }
.bring__mark .nk-star { width: 14px; height: 14px; opacity: .55; }
.bring__mark .nk-icon { width: 16px; height: 16px; }
.is-now .bring__mark { background: var(--nk-lit); box-shadow: 0 0 0 5px var(--nk-primary-soft), var(--nk-lit-glow); color: var(--nk-on-lit); }
.is-now .bring__mark .nk-star { opacity: 1; }
.is-done .bring__mark { color: var(--nk-primary-ink); }
.bring__text { min-width: 0; }
.bring__text h3 { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.bring__text p { margin: 5px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.bring__text .bring__note { color: var(--nk-ink); }
.bring__far { --left-w: 260px; display: flex; align-items: center; gap: 14px; }
.bring__far .left { flex: 0 1 auto; min-width: 80px; }
.bring__far span:last-child { flex: none; }
.bring__own { margin: 6px 0 0; padding: 0; border: 0; background: none; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); text-align: start; cursor: pointer; }
.bring__own:hover { text-decoration: underline; text-underline-offset: 3px; }
.bring__command { display: block; box-sizing: border-box; max-width: 100%; margin-top: 10px; padding: 7px 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; border-radius: var(--nk-r-row); background: var(--nk-surface-sunken); color: var(--nk-ink); font: 400 12px/1.5 var(--nk-font-mono); letter-spacing: 0; }
.bring__step:not(.is-now) h3 { color: var(--nk-ink-2); }
</style>
