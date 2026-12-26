<template>
  <header class="head" data-testid="session-head">
    <template v-if="row">
      <template v-if="row.project"><span class="head__crumb">{{ row.project }}</span><NekoIcon :icon="iconChevRight" class="head__sep" /></template>
      <h1 class="head__title">{{ row.name }}</h1>
      <span class="head__kind" :style="{ color: kind.tag ? kindColor(row.runtime) : undefined }">{{ kind.short ?? t('kind.house') }}<template v-if="account"> · {{ account }}</template></span>
      <span v-if="row.preset" class="head__state"><span :class="{ 'is-stuck': isStuck(row) }">{{ t(isStuck(row) ? 'status.stuck' : `status.${status}`) }}</span><span v-if="since" class="nk-num">{{ since }}</span></span>
    </template>
    <span class="head__tools">
      <button v-if="row?.commission && !row.archived" type="button" class="nk-winbtn" :aria-label="t(overview.place.value === 'off' ? 'board.overview.open' : 'board.overview.close')" :title="t(overview.place.value === 'off' ? 'board.overview.open' : 'board.overview.close')" :aria-pressed="overview.place.value !== 'off'" data-testid="overview-toggle" @click="overview.toggle"><NekoIcon :icon="iconPanel" class="head__panel" /></button>
      <ActionMenu v-if="row?.preset" :items="menu" :label="t('shell.more')" testid="session-more" @select="emit('menu', $event)" />
      <span v-if="row?.preset" class="head__gap" />
      <WindowButtons />
    </span>
  </header>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { iconBell, iconChevRight, iconPanel, iconPin, iconUsers } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ActionMenu from '@/components/console/ActionMenu.vue'
import WindowButtons from './WindowButtons.vue'
import { useOverview } from '../board/overview'
import { spanWords } from '../format'
import type { SessionRow } from '../journal/types'
import { kindColor, kindOf } from '../kinds'
import { mayPin } from '../sessions/groups'
import { useNoticeChoice } from '../sessions/notice'
import { isStuck, statusOf } from '../sessions/status'
import { useAgencyStore } from '../store'
import { signInName } from '../summon/accounts'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** The line above the conversation: whose it is, how it is doing; the window's own buttons at its end. */
const props = defineProps<{ row: SessionRow | null }>()
const emit = defineEmits<{ menu: [what: string] }>()
const words = useWords()
const { t } = words
const now = useNow()
const store = useAgencyStore()
/** Which of the user's sign-ins it works with, where they have several of its kind. */
const account = computed(() => (props.row?.account && !props.row.account.gone && store.several.has(props.row.runtime) ? signInName(props.row.account, words) : ''))
const overview = useOverview()
const kind = computed(() => kindOf(props.row?.runtime ?? 'builtin'))
const status = computed(() => (props.row ? statusOf(props.row) : 'idle'))
const since = computed(() => {
  const at = props.row?.commission?.started_at
  return status.value === 'working' && at ? spanWords(now.value - at, words) : ''
})
/** One that goes on in another program has none of the host's tools, and so nobody to ask in. */
const { allowed, on: told } = useNoticeChoice()
const menu = computed(() => [
  ...(props.row && mayPin(props.row) && (!props.row.archived || props.row.pinned_at) ? [{ id: 'pin', label: t(props.row.pinned_at ? 'rail.pin.off' : 'rail.pin.on'), icon: iconPin }] : []),
  ...(props.row?.outside ? [] : [{ id: 'partners', label: t('kinds.partners.entry'), icon: iconUsers }]),
  { id: 'console', label: t('shell.inConsole'), icon: iconPanel },
  // Of all of them, not of this one alone.
  ...(allowed.value === 'unsupported' ? [] : [{
    id: 'notice', label: t('rail.notice.entry'), icon: iconBell, divided: true,
    ...(allowed.value === 'denied' ? { disabled: true, note: t('rail.notice.blocked') } : { note: t(told.value ? 'rail.notice.isOn' : 'rail.notice.isOff') }),
  }]),
])
</script>

<style scoped>
.head { display: flex; align-items: center; gap: 12px; min-width: 0; height: 56px; padding: 0 12px 0 28px; -webkit-app-region: drag; user-select: none; }
.head__crumb { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); }
.head__sep { width: 14px; height: 14px; color: var(--nk-ink-3); }
.head__title { flex: 0 1 auto; min-width: 4em; margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-fw-title-strong) var(--nk-fs-xl)/1.4 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .12em); }
.head__kind { flex: none; margin-inline-start: 2px; color: var(--nk-ink-2); font: 400 12px/1 var(--nk-font-mono); letter-spacing: 0; }
.head__state { display: inline-flex; flex: 0 1000 auto; align-items: baseline; gap: 8px; min-width: 0; margin-inline-start: 8px; overflow: hidden; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: calc(var(--nk-ls) * .06em); }
.head__state .is-stuck { color: var(--nk-warn); font-weight: 600; }
.head__state .nk-num { font-size: 13px; }
.head__tools { display: flex; flex: none; align-items: center; gap: 6px; margin-inline-start: auto; -webkit-app-region: no-drag; }
.head__panel { width: 18px; height: 18px; scale: -1 1; }
.head__gap { width: 1px; height: 16px; margin: 0 6px; background: var(--nk-line); }
</style>
