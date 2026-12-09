<template>
  <section class="team-tasks nk-card" data-testid="team-tasks" :aria-label="tt('teamTasks.whose', { name: title })">
    <header class="head">
      <h3 class="title">{{ tt('teamTasks.title') }}</h3>
      <span class="whose">{{ tt('teamTasks.whose', { name: title }) }}</span>
      <!-- Said each time: the host keeps no earlier state of the list. -->
      <span class="now" data-testid="team-tasks-now">
        {{ tt('teamTasks.now') }}<template v-if="updated"> · {{ tt('teamTasks.updated', { time: updated }) }}</template>
      </span>
      <span class="grow" />
      <el-button text size="small" data-testid="team-tasks-close" @click="emit('close')">{{ tt('teamTasks.close') }}</el-button>
    </header>
    <p v-if="replayAt" class="replaying nk-accent-card nk-accent-card--warn" role="status" data-testid="team-tasks-replaying">
      {{ tt('teamTasks.replaying', { time: replayAt }) }}
    </p>
    <p v-if="!list && failed" class="muted" role="status" data-testid="team-tasks-error">{{ tt('teamTasks.unreadable') }}</p>
    <p v-else-if="!list" class="muted">{{ t('power.activity.loading') }}</p>
    <!-- Empty only where nothing was left out: what the host did not give may be this team's. -->
    <p v-else-if="!shown.length && !list.more" class="muted" data-testid="team-tasks-empty">{{ tt('teamTasks.empty') }}</p>
    <template v-else>
      <template v-if="shown.length">
        <p class="summary" data-testid="team-tasks-summary">{{ tt(counts.stuck ? 'teamTasks.summaryStuck' : 'teamTasks.summary', counts) }}</p>
        <ol class="rows">
          <TeamTaskItem v-for="task in shown" :key="task.id" :task="task" :tasks="list.tasks" :owner="ownerWord(task)" />
        </ol>
      </template>
      <p v-if="list.more" class="muted" data-testid="team-tasks-more">{{ tt('teamTasks.more', { count: list.more }) }}</p>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getTeamTasks } from '@/api/console'
import type { BoardCard, TeamTask, TeamTaskList } from '@/api/console'
import { familiarName } from '../powerFormat'
import { clockTime } from './activity'
import TeamTaskItem from './TeamTaskItem.vue'
import { ownerCard, tally, tasksOf, tasksOfTeam } from './teamTasks'
import { useTeamTaskWords } from './teamTaskWords'

/**
 * The list a leader shares with its team, as it stands now, read again every few seconds while it is shown.
 * `memberCommissions` are the commissions of the team's members: what the host keeps on the list of
 * another team the leader formed before is left out. `replayAt` is the moment the colony is replayed
 * to, when it is: the list is not as it stood then, and that is said above it.
 */
const props = defineProps<{
  leader: BoardCard; members: BoardCard[]; memberCommissions: string[]; title: string; replayAt: string | null
}>()
const emit = defineEmits<{ close: [] }>()
const { t, te } = useI18n()
const tt = useTeamTaskWords()

const POLL_MS = 3000
const POLL_FAILED_MS = 15000
const list = ref<TeamTaskList | null>(null)
const failed = ref(false)
let timer: ReturnType<typeof setTimeout> | null = null
let turn = 0
let alive = true

const updated = computed(() => (list.value?.updated_at ? clockTime(list.value.updated_at, true) : ''))
const shown = computed(() => (list.value ? tasksOfTeam(list.value.tasks, new Set(props.memberCommissions)) : []))
const counts = computed(() => tally(shown.value))

/** The one that took a task: by the name the leader gave it, with what kind of familiar it is where that is known. */
function ownerWord(task: TeamTask): string {
  if (!task.owner) return ''
  const card = ownerCard(task, props.leader, props.members)
  const kind = card ? familiarName(card, t, te) : ''
  return kind && kind !== task.owner ? `${task.owner} · ${kind}` : task.owner
}

async function load() {
  const mine = ++turn
  if (timer) clearTimeout(timer)
  timer = null
  let wait = POLL_MS
  try {
    const answer = await getTeamTasks(props.leader.id, list.value?.revision)
    if (mine !== turn) return
    // Unchanged since it was read: what is shown stays, and nothing was sent again.
    if (!(answer?.unchanged === true && list.value)) list.value = tasksOf(answer)
    failed.value = false
  } catch {
    if (mine !== turn) return
    // What was read last stays shown; with nothing read yet, that it cannot be is said.
    failed.value = true
    wait = POLL_FAILED_MS
  } finally {
    if (mine === turn && alive && !document.hidden) timer = setTimeout(() => void load(), wait)
  }
}

function onVisibility() {
  if (!document.hidden && alive) void load()
}

watch(() => props.leader.id, () => {
  list.value = null
  failed.value = false
  void load()
})
onMounted(() => {
  document.addEventListener('visibilitychange', onVisibility)
  void load()
})
onBeforeUnmount(() => {
  alive = false
  document.removeEventListener('visibilitychange', onVisibility)
  if (timer) clearTimeout(timer)
})
</script>

<style scoped>
/* Comes down from the team's name above it, and goes back up there (the colony's `<Transition name="team-tasks">`). */
.team-tasks { display: flex; flex-direction: column; gap: var(--nk-s-2); padding: var(--nk-s-4) var(--nk-s-5); animation: nk-pm-dropdown-in var(--nk-t-base) var(--nk-ease) backwards; }
.team-tasks.team-tasks-leave-active { transition: opacity var(--nk-t-fast) var(--nk-ease), translate var(--nk-t-fast) var(--nk-ease); }
.team-tasks.team-tasks-leave-to { opacity: 0; translate: 0 var(--nk-drop-shift, -8px); }
.head { display: flex; flex-wrap: wrap; align-items: baseline; column-gap: var(--nk-s-3); row-gap: var(--nk-s-1); }
.title { margin: 0; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); color: var(--nk-ink); }
.whose { font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); color: var(--nk-ink-2); }
.now { font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-2); font-variant-numeric: tabular-nums; }
.grow { flex: 1; }
.head :deep(.el-button) { align-self: center; }
.replaying { margin: 0; padding: var(--nk-s-2) var(--nk-s-3) var(--nk-s-2) var(--nk-s-4); border-radius: var(--nk-r-ctl); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); color: var(--nk-warn); }
.summary, .muted { margin: 0; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-2); }
.rows { margin: 0; padding: 0; max-height: min(64vh, 680px); overflow: auto; list-style: none; }
@media (prefers-reduced-motion: reduce) {
  .team-tasks { animation: none; }
  .team-tasks.team-tasks-leave-active { transition: none; }
}
</style>
