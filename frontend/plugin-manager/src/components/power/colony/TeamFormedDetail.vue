<template>
  <div class="split" data-testid="team-split">
    <ul class="members">
      <li v-for="(member, index) in members" :key="`${member.name}:${index}`" class="member" :data-member="member.name">
        <p class="who">
          <span class="name">{{ member.name || kind(member.preset) }}</span>
          <span class="kind">{{ [member.name ? kind(member.preset) : '', member.writes ? tt('teamTasks.writes') : ''].filter(Boolean).join(' · ') }}</span>
        </p>
        <ol v-if="list && owned(member).length" class="tasks">
          <TeamTaskItem v-for="task in owned(member)" :key="task.id" :task="task" :tasks="list.tasks" />
        </ol>
        <p v-else-if="list" class="muted">{{ tt('teamTasks.noTask') }}</p>
      </li>
    </ul>
    <div class="foot">
      <p class="muted" data-testid="team-split-source">
        {{ !list ? (failed ? tt('teamTasks.unreadable') : t('power.activity.loading')) : !current && !anyOwned ? tt('teamTasks.briefsGone') : tt('teamTasks.briefsNow') }}
      </p>
      <el-button size="small" data-testid="team-only" :aria-pressed="only" @click="emit('only')">
        {{ only ? t('power.activity.allTeams') : tt('teamTasks.only') }}
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getTeamTasks } from '@/api/console'
import type { TeamTaskList, TimelineEntry } from '@/api/console'
import TeamTaskItem from './TeamTaskItem.vue'
import { membersOf } from './teamScope'
import { tasksOf, tasksOfMember } from './teamTasks'
import { useTeamTaskWords } from './teamTaskWords'

/**
 * Who a team was formed with, as the entry that tells of it says, and what each took, as the
 * leader's list has it now. A member's tasks are those the host keeps as its own (by its
 * commission), which stay on the list while the leader's session does; one the host keeps nothing
 * of is the member's by its name only while the leader is still at the commission the team was
 * formed for (`current`): later, the same name may be another team's.
 */
const props = defineProps<{ entry: TimelineEntry; current: boolean; only: boolean }>()
const emit = defineEmits<{ only: [] }>()
const { t, te } = useI18n()
const tt = useTeamTaskWords()

const members = computed(() => membersOf(props.entry))
const list = ref<TeamTaskList | null>(null)
const failed = ref(false)

const kind = (preset: string) => (preset && te(`power.home.presets.${preset}`) ? t(`power.home.presets.${preset}`) : preset)
// Whether the list was read while the leader was at the team's commission: only then is it the team's, and a part is told by name.
const readWhileCurrent = ref(false)
const owned = (member: (typeof members.value)[number]) => (
  list.value ? tasksOfMember(member, list.value.tasks, props.current && readWhileCurrent.value) : []
)
const anyOwned = computed(() => members.value.some(member => owned(member).length > 0))

// Read when opened; read again once the board says the leader is at the team's commission, where it was read before
// that: what was read while it was not is not told by name. An answer overtaken by a later read is not shown.
let turn = 0
async function read() {
  const leader = props.entry.session_id
  // An entry that names no leader: there is no list to read.
  if (!leader) {
    failed.value = true
    return
  }
  const mine = ++turn
  const current = props.current
  try {
    const got = tasksOf(await getTeamTasks(leader))
    if (mine !== turn) return
    list.value = got
    readWhileCurrent.value = current
  } catch {
    if (mine === turn) failed.value = true
  }
}
onMounted(read)
watch(() => props.current, now => { if (now && !readWhileCurrent.value) void read() })
</script>

<style scoped>
/* Opens down from its line, and fades as it closes (the list's `<Transition name="split">`). */
.split {
  display: flex; flex-direction: column; gap: var(--nk-s-2); margin: 0 0 var(--nk-s-2) 54px; padding: var(--nk-s-2) var(--nk-s-3);
  border-radius: var(--nk-r-ctl); background: var(--nk-surface-2); animation: nk-pm-dropdown-in var(--nk-t-base) var(--nk-ease) backwards;
}
.split.split-leave-active { transition: opacity var(--nk-t-fast) var(--nk-ease); }
.split.split-leave-to { opacity: 0; }
.members { display: flex; flex-direction: column; gap: var(--nk-s-2); margin: 0; padding: 0; list-style: none; }
.who { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--nk-s-2); margin: 0; }
.name { font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); color: var(--nk-ink); }
.kind, .muted { font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-2); }
.muted { margin: 0; }
.tasks { margin: 0; padding: 0; list-style: none; }
.foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--nk-s-2); }
@media (prefers-reduced-motion: reduce) {
  .split { animation: none; }
  .split.split-leave-active { transition: none; }
}
</style>
