<template>
  <div v-if="view.files.length || view.artifacts.length || trouble" class="tail">
    <ul v-if="files.length || view.artifacts.length" class="tail__files" data-testid="turn-files">
      <li v-for="file in files" :key="file.path">
        <NekoIcon :icon="iconFile" class="tail__icon" /><span class="tail__path">{{ file.path }}</span>
        <span class="tail__count">
          <span v-if="file.status === 'deleted'" class="minus">{{ t('tail.gone') }}</span>
          <span v-else-if="file.status === 'added'" class="plus">{{ t('tail.new') }}</span>
          <template v-else><span v-if="file.added" class="plus">+{{ file.added }}</span><span v-if="file.deleted" class="minus">−{{ file.deleted }}</span></template>
        </span>
      </li>
      <li v-if="view.files.length > SHOWN && !all"><button type="button" class="textlink" @click="all = true">{{ n('tail.moreFiles', view.files.length - SHOWN) }}</button></li>
      <li v-for="item in view.artifacts" :key="item.id" class="tail__made">
        <a v-if="isPicture(item.mime) && !unseen.has(item.id)" class="tail__picture" :href="urlOf(item.id)" target="_blank" rel="noopener noreferrer" @click="handleExternalLinkClick($event, urlOf(item.id))"><img :src="urlOf(item.id)" :alt="item.name" loading="lazy" @error="unseen.add(item.id)"></a>
        <template v-else><NekoIcon :icon="iconGift" class="tail__icon" /><span class="tail__path">{{ item.name }}</span></template>
        <span class="tail__count">{{ formatBytes(item.bytes) }}</span>
      </li>
    </ul>
    <!-- What went wrong, why, and what can be done about it. -->
    <div v-if="trouble" class="trouble" :data-trouble="trouble.kind" data-testid="turn-trouble">
      <strong>{{ trouble.what }}</strong>
      <p v-if="trouble.why">{{ trouble.why }}</p>
      <p v-if="trouble.how">{{ trouble.how }}</p>
      <div v-if="latest && !row.archived && trouble.act" class="trouble__acts">
        <button type="button" class="nk-btn nk-btn--sm" :class="trouble.kind === 'stuck' ? 'nk-btn--primary' : 'nk-btn--secondary'" :disabled="busy" data-testid="trouble-act" @click="act">
          <span>{{ trouble.act }}</span>
        </button>
        <span v-if="said" class="trouble__said" role="status">{{ said }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconFile, iconGift } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { getCommissionArtifactContentUrl } from '@/api/console'
import { describeConsoleError, formatBytes } from '@/components/power/powerFormat'
import { handleExternalLinkClick } from '@/utils/openExternal'
import { useBuiltin } from '../journal/client'
import type { TurnView } from '../journal/turns'
import type { SessionRow } from '../journal/types'
import { kindOf } from '../kinds'
import { useAgencyStore } from '../store'
import { useWords } from '../words'
import { useOutsideWords } from '../outside/words'

/** What came of a turn: the files it changed, what it handed over; and a word on one that did not get done. */
const props = defineProps<{ view: TurnView; row: SessionRow; latest: boolean }>()
const { t, n, has } = useWords()
const { t: tt, te } = useI18n()
const store = useAgencyStore()
const notTakenUp = useOutsideWords()
const SHOWN = 6
const all = ref(false)
/** Pictures that cannot be fetched any more: a line like any other file. */
const unseen = reactive(new Set<string>())
const files = computed(() => (all.value ? props.view.files : props.view.files.slice(0, SHOWN)))
const urlOf = (id: string) => getCommissionArtifactContentUrl(props.view.commission ?? '', id)
/** What the host gives out of what was handed over: these four, and nothing else. */
const PICTURES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
const isPicture = (mime: string) => PICTURES.has(mime.split(';', 1)[0]!.trim().toLowerCase())

const stuck = computed(() => {
  const commission = props.row.commission
  return props.latest && commission && commission.id === props.view.commission ? commission.stuck_on_runtime ?? null : null
})
/** Why, in the page's own words where it has some; what the host wrote is for people who know its names. */
const whyOf = (code: string | null | undefined, reason: string) => (code && has(`trouble.why.${code}`) ? t(`trouble.why.${code}`) : notTakenUp(code) || reason)
const words = computed(() => props.view.briefs[props.view.briefs.length - 1]?.text.trim() ?? '')
/** Its sign-in stands in the way: it goes on once the user has seen to that. With one that was removed it never does, and the house takes it where it can. */
const ofAccount = computed(() => Boolean(stuck.value?.code?.startsWith('account_')) && !(stuck.value?.code === 'account_gone' && stuck.value.builtin))
const trouble = computed(() => {
  if (stuck.value && !ofAccount.value) {
    const kind = kindOf(stuck.value.wanted).full ?? t('kind.house')
    return { kind: 'stuck', what: t('trouble.stuck', { kind }), why: whyOf(stuck.value.code, stuck.value.reason), how: t('trouble.stuckHow', { kind }), act: t('trouble.useHouse') }
  }
  const end = stuck.value ? 'blocked' : props.view.end
  const { code, reason } = stuck.value ?? props.view
  const why = whyOf(code, reason)
  // Without words it was told there is nothing to try again with, and without its account it cannot.
  const again = words.value && code !== 'account_gone' ? t('trouble.again') : ''
  if (end === 'failed') return { kind: 'failed', what: t('trouble.failed'), why, how: '', act: again }
  if (end === 'blocked') return { kind: 'blocked', what: t('trouble.blocked'), why, how: '', act: again }
  if (end === 'stopped') return { kind: 'stopped', what: t('trouble.stopped'), why: '', how: '', act: '' }
  return null
})
const busy = ref(false)
const said = ref('')
async function act() {
  if (busy.value) return
  busy.value = true
  said.value = ''
  try {
    if (trouble.value?.kind === 'stuck') {
      await useBuiltin(props.view.commission ?? '')
      if (!store.live) await store.loadSessions()
    } else {
      await store.say(props.row.id, words.value, 'start')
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
.tail__made img { display: block; max-width: 240px; max-height: 160px; border-radius: var(--nk-r-ctl); box-shadow: 0 0 0 .75px var(--nk-card-edge); }
.plus { color: var(--nk-ok); }
.minus { color: var(--nk-danger); }
.textlink { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.textlink:hover { color: var(--nk-hover-ink); text-decoration: underline; text-underline-offset: 3px; }
.trouble { display: grid; justify-items: start; row-gap: 4px; padding: 14px 18px 16px; border-radius: var(--nk-r-card); background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); }
.trouble strong { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.trouble p { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.trouble__acts { display: flex; align-items: center; gap: 12px; margin-top: 10px; }
.trouble__said { color: var(--nk-danger); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.trouble[data-trouble="stopped"] { padding: 0; background: none; box-shadow: none; }
.trouble[data-trouble="stopped"] strong { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
