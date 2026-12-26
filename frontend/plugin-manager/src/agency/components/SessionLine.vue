<template>
  <button
    type="button" class="line" :class="{ 'line--strip': strip, 'line--nested': nested && !strip, 'line--more': nested === 'more' && !strip }" :aria-current="current ? 'true' : undefined" :aria-label="aloud" :title="strip ? row.name : undefined"
    :data-session="row.id" :data-status="status"
  >
    <FamiliarBadge :avatar="row.avatar" :preset="row.preset" :runtime="row.runtime" :pose="poseOf(row)" :mark="mark" moves />
    <template v-if="!strip">
      <span class="line__text">
        <span class="line__name">{{ row.name }}</span>
        <span class="line__doing">{{ doing }}</span>
      </span>
      <span class="line__end">
        <i v-if="status === 'unread'" class="nk-status-dot nk-status-dot--ok line__dot" />
        <template v-else>{{ agoWords(row.last_active_at, now, words) }}</template>
      </span>
    </template>
    <i v-else-if="status === 'unread'" class="nk-status-dot nk-status-dot--ok line__dot" />
  </button>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import FamiliarBadge from './FamiliarBadge.vue'
import { askLine } from '../asks'
import { agoWords } from '../format'
import type { SessionRow } from '../journal/types'
import { kindOf } from '../kinds'
import { accountStop, poseOf, statusOf } from '../sessions/status'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** One familiar in the list: its head, its name, what it is at, and when it last moved. */
const props = withDefaults(defineProps<{ row: SessionRow; current: boolean; strip?: boolean; nested?: 'first' | 'more' }>(), { strip: false, nested: undefined })
const words = useWords()
const { t, has } = words
const { t: tt, te } = useI18n()
const now = useNow()
const status = computed(() => statusOf(props.row))
const mark = computed(() => (status.value === 'waiting' ? 'waiting' as const : status.value === 'failed' ? 'failed' as const : null))
const doing = computed(() => {
  const { row } = props
  if (status.value === 'waiting') return row.ask ? askLine(row.ask, { t, has }, tt, te) : t('status.waiting')
  const stop = accountStop(row.commission?.stuck_on_runtime?.code, row.account)
  if (stop) return t(`kinds.stuck.${stop}.row`)
  if (row.commission?.stuck_on_runtime) return t('row.stuck', { kind: kindOf(row.commission.stuck_on_runtime.wanted).short ?? t('kind.house') })
  if (row.state === 'compacting') return t('status.compacting')
  return row.doing || t(`status.${status.value}`)
})
const aloud = computed(() => t('row.aloud', { name: props.row.name, kind: kindOf(props.row.runtime).full ?? t('kind.house'), status: t(`status.${status.value}`) }))
</script>

<style scoped>
.line {
  position: relative; display: grid; grid-template-columns: 40px minmax(0, 1fr) auto; align-items: center; column-gap: 14px; width: 100%; height: 58px; padding: 0 12px 0 10px;
  border: 0; border-radius: var(--nk-r-ctl); background: none; cursor: pointer; text-align: start; transition: background var(--nk-t-base) var(--nk-ease), box-shadow var(--nk-t-base) var(--nk-ease);
}
.line:hover { background: color-mix(in srgb, var(--nk-card) 60%, transparent); }
/* The one that is shown: a white ground and a fine line in the main color. Its words keep their color, and it is not lit:
   it stays that way for long, and what is lit draws the eye. */
.line[aria-current="true"] {
  background: color-mix(in srgb, var(--nk-primary) 8%, var(--nk-card));
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--nk-primary) 75%, transparent), 0 0 0 4px color-mix(in srgb, var(--nk-primary) 14%, transparent);
}
.line__text { display: grid; row-gap: 3px; min-width: 0; }
.line__name, .line__doing { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.line__name { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.line__doing { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
/* Told apart without being read: what wants the user, what is going on or new, and what rests. */
.line:is([data-status="working"], [data-status="helpers"], [data-status="unread"]) .line__doing { color: var(--nk-ink-ice); }
.line:is([data-status="waiting"], [data-status="failed"]) .line__doing { color: var(--nk-warn); font-weight: 600; }
.line[data-status="failed"] .line__doing { color: var(--nk-danger); }
.line__end { align-self: start; padding-top: 12px; color: var(--nk-ink-2); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; white-space: nowrap; }
.line__dot { display: block; width: 8px; height: 8px; margin-top: 4px; box-shadow: 0 0 0 3px color-mix(in srgb, var(--nk-dot-ok) 22%, transparent); }
.line--strip { display: grid; grid-template-columns: 40px; justify-content: center; width: 52px; height: 52px; padding: 0; }
.line--strip .line__dot { position: absolute; right: 4px; top: 4px; margin: 0; }
@media (prefers-reduced-motion: reduce) { .line { transition: none; } }
.line--nested { width: calc(100% - 30px); margin-inline-start: 30px; }
.line--nested::before { content: ""; position: absolute; left: -9px; top: -9px; width: 13px; height: 38px; border: solid var(--nk-line-strong); border-width: 0 0 1.5px 1.5px; border-end-start-radius: 10px; opacity: .55; }
.line--more::before { top: -32px; height: 61px; }
</style>
