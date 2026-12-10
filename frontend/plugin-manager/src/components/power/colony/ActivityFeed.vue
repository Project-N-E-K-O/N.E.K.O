<template>
  <section class="feed" data-testid="activity-feed">
    <p v-if="onlyTeam" class="muted" role="status" data-testid="activity-only-team">
      {{ t('power.activity.onlyTeam', { name: onlyTeam.name }) }}
      <el-button size="small" data-testid="activity-all" @click="onlyTeam = null">{{ t('power.activity.allTeams') }}</el-button>
    </p>
    <p v-if="!rows.length" class="muted">{{ loading ? t('power.activity.loading') : t('power.activity.nothing') }}</p>
    <ol v-else ref="list" class="rows" :style="opened.size ? ROOMY : undefined">
      <li v-if="left > 0" class="muted">
        <el-button size="small" data-testid="activity-earlier" @click="showEarlier">
          {{ t('power.activity.earlierLeftOut', { count: left }) }}
        </el-button>
      </li>
      <li
        v-for="row in rows"
        :key="row.entry.cursor"
        class="row"
        :class="{ now: row.index === shownNow, later: current !== null && row.index > current }"
        :data-entry="row.entry.kind"
      >
        <div class="row-line">
          <button type="button" class="pick" :title="t('power.activity.showMoment')" @click="emit('pick', row.index)">
            <time>{{ clockTime(row.entry.at) }}</time>
            <span class="line">{{ row.line }}</span>
          </button>
          <!-- Of a team that was formed: who took which part, opened under the line. -->
          <el-button
            v-if="row.entry.kind === 'team_formed'" size="small" style="margin-right: 4px" data-testid="team-split-toggle"
            :aria-expanded="opened.has(row.entry.cursor)" @click="toggle(row.entry.cursor)"
          >
            {{ opened.has(row.entry.cursor) ? t('power.activity.splitHide') : t('power.activity.split') }}
          </el-button>
        </div>
        <Transition name="split">
          <TeamFormedDetail
            v-if="row.entry.kind === 'team_formed' && opened.has(row.entry.cursor)"
            :entry="row.entry" :current="isCurrent(row.entry)" :only="onlyTeam?.commission === row.entry.commission_id"
            @only="toggleOnly(row.entry)"
          />
        </Transition>
      </li>
    </ol>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { TimelineEntry } from '@/api/console'
import { clockTime, describeEntry, toldInFeed } from './activity'
import { TeamFormedDetail } from './teamLazy'
import { ofTeam, teamScope } from './teamScope'

/**
 * What happened among the familiars, a line each, the latest at the bottom.
 * `current` is the entry the colony is replayed up to (null: now); pressing
 * a line asks to be shown that moment. `teamNow` gives the commission a leader
 * is at now, where the page knows it: the list a team shares is that one's.
 */
const props = defineProps<{
  entries: TimelineEntry[]
  current: number | null
  nameOf: (sessionId: string | null | undefined) => string
  teamNow?: (sessionId: string | null | undefined) => string | null
  loading?: boolean
}>()
const emit = defineEmits<{ pick: [index: number] }>()
const { t, te } = useI18n()
const list = ref<HTMLElement | null>(null)
// So many lines are drawn at first: the latest, or those around the moment shown. Pressing the
// line that says how many are left out draws as many more of those before them.
const SHOWN = 200
const shown = ref(SHOWN)
// The lines of teams that were formed whose split is open, by cursor.
const opened = ref(new Set<string>())
// With a split open the list has more room: what it opens is read in it, not scrolled past.
const ROOMY = { maxHeight: '520px' }
// The one team whose lines alone are listed, told by the commission it was formed for; null: everyone's.
const onlyTeam = ref<{ commission: string; name: string } | null>(null)
const onlyOf = computed(() => (onlyTeam.value ? teamScope(props.entries, onlyTeam.value.commission) : null))
// The team listed alone is gone from what is held (another project's lines are shown now, or its own were let go): everyone's again.
watch(() => props.entries, entries => {
  const team = onlyTeam.value
  if (team && !entries.some(entry => entry.kind === 'team_formed' && entry.commission_id === team.commission)) onlyTeam.value = null
})

// Where the entries the list has a line for are (`toldInFeed`; of the one team, while only it is listed). The others
// are still there to replay, but are neither drawn nor counted: the lines drawn are the latest so many of those,
// however many others lie between.
const told = computed(() => props.entries.flatMap((entry, index) => {
  const scope = onlyOf.value
  return toldInFeed(entry) && (!scope || ofTeam(entry, scope)) ? [index] : []
}))
const window = computed(() => {
  const total = props.entries.length
  const end = Math.floor(props.current === null ? total : Math.min(total, props.current + 1 + SHOWN / 4))
  const before = told.value.filter(index => index < end)
  return { left: Math.max(0, before.length - shown.value), drawn: before.slice(-shown.value) }
})
const left = computed(() => window.value.left)
// The line marked as the moment replayed: that moment's own, or, where the list has no line for it,
// the line of what happened last before it.
const shownNow = computed(() => {
  const current = props.current
  if (current === null) return null
  const before = told.value.filter(index => index <= current)
  return before.length ? before[before.length - 1] : null
})
const rows = computed(() => window.value.drawn.map(index => {
  const entry = props.entries[index]
  return { entry, index, line: describeEntry(entry, props.nameOf, t, te) }
}))

function toggle(cursor: string) {
  const next = new Set(opened.value)
  if (!next.delete(cursor)) next.add(cursor)
  opened.value = next
}
/** Whether the list the leader shares now is the one of the team an entry formed: its leader is still at that commission. */
function isCurrent(entry: TimelineEntry): boolean {
  const now = props.teamNow?.(entry.session_id)
  return Boolean(now && entry.commission_id && now === entry.commission_id)
}
function toggleOnly(entry: TimelineEntry) {
  const commission = entry.commission_id
  if (!commission || onlyTeam.value?.commission === commission) onlyTeam.value = null
  else onlyTeam.value = { commission, name: props.nameOf(entry.session_id) }
}

/** Draw as many more of the entries before those drawn, and stay at the line that was at the top. */
async function showEarlier() {
  const box = list.value
  const before = box ? box.scrollHeight - box.scrollTop : 0
  shown.value += SHOWN
  await nextTick()
  if (box) box.scrollTop = box.scrollHeight - before
}

// What is new comes at the bottom and is scrolled to, unless the user went up to read what came
// before: then the list stays where it is read. While a moment is replayed, that moment is
// scrolled to; back from a moment to now, the list is at its end again, wherever the moment was.
const NEAR_END_PX = 40
watch(() => [props.entries.length, props.current] as const, async ([, current], before) => {
  // Looked at before the new lines are drawn: where the list stood as the user left it.
  const was = list.value
  const atEnd = !was || was.scrollHeight - was.scrollTop - was.clientHeight <= NEAR_END_PX
  const backToNow = current === null && before !== undefined && before[1] !== null
  await nextTick()
  const box = list.value
  if (!box) return
  if (current !== null) box.querySelector('.row.now')?.scrollIntoView?.({ block: 'nearest' })
  else if (atEnd || backToNow) box.scrollTop = box.scrollHeight
}, { immediate: true })
</script>

<style scoped>
.muted { margin: 0; padding: 6px 0; color: var(--nk-ink-2); font-size: var(--nk-fs-xs); list-style: none; }
.rows { margin: 0; padding: 0; max-height: 240px; overflow: auto; list-style: none; }
.row { border-top: 1px solid var(--nk-card-edge); }
.row.now { background: var(--nk-primary-soft); }
.row.later { opacity: 0.4; }
.row-line { display: flex; align-items: center; }
.pick { display: flex; flex: 1; min-width: 0; gap: 10px; width: 100%; padding: 5px 4px; font: inherit; font-size: var(--nk-fs-sm); color: inherit; text-align: left; background: none; border: 0; cursor: pointer; }
.pick time { flex: none; width: 44px; color: var(--nk-ink-2); font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; }
.line { min-width: 0; overflow-wrap: anywhere; }
</style>
