<template>
  <div class="split" data-testid="team-split">
    <ul class="members">
      <li v-for="(member, index) in members" :key="`${member.name}:${index}`" class="member" :data-member="member.name">
        <p class="who">
          <span class="name">{{ member.name || kind(member.preset) }}</span>
          <span class="kind">{{ [member.name ? kind(member.preset) : '', member.writes ? tt('teamTasks.writes') : ''].filter(Boolean).join(' · ') }}</span>
        </p>
        <ol v-if="current && list && owned(member.name).length" class="tasks">
          <TeamTaskItem v-for="task in owned(member.name)" :key="task.id" :task="task" :tasks="list.tasks" />
        </ol>
        <p v-else-if="current && list" class="muted">{{ tt('teamTasks.noTask') }}</p>
      </li>
      <!-- What nobody of the team took yet is on the list all the same. -->
      <li v-if="current && list && untaken.length" class="member" data-member="">
        <p class="who"><span class="name">{{ tt('teamTasks.nobody') }}</span></p>
        <ol class="tasks">
          <TeamTaskItem v-for="task in untaken" :key="task.id" :task="task" :tasks="list.tasks" />
        </ol>
      </li>
    </ul>
    <div class="foot">
      <p class="muted" data-testid="team-split-source">
        {{ !current ? tt('teamTasks.briefsGone') : list ? tt('teamTasks.briefsNow') : failed ? tt('teamTasks.unreadable') : t('power.activity.loading') }}
      </p>
      <el-button size="small" data-testid="team-only" :aria-pressed="only" @click="emit('only')">
        {{ only ? t('power.activity.allTeams') : tt('teamTasks.only') }}
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getTeamTasks } from '@/api/console'
import type { TeamTaskList, TimelineEntry } from '@/api/console'
import TeamTaskItem from './TeamTaskItem.vue'
import { membersOf } from './teamScope'
import { tasksOf, tasksOwnedBy } from './teamTasks'
import { useTeamTaskWords } from './teamTaskWords'

/**
 * Who a team was formed with, as the entry that tells of it says, and what each took, as the
 * leader's list has it now. The list is the one of the commission the leader is at now
 * (`current`): of a team formed for an earlier one, only who was in it is shown.
 */
const props = defineProps<{ entry: TimelineEntry; current: boolean; only: boolean }>()
const emit = defineEmits<{ only: [] }>()
const { t, te } = useI18n()
const tt = useTeamTaskWords()

const members = computed(() => membersOf(props.entry))
const list = ref<TeamTaskList | null>(null)
const failed = ref(false)

const kind = (preset: string) => (preset && te(`power.home.presets.${preset}`) ? t(`power.home.presets.${preset}`) : preset)
const owned = (name: string) => (list.value ? tasksOwnedBy(name, list.value.tasks) : [])
const untaken = computed(() => list.value?.tasks.filter(task => !task.owner) ?? [])

onMounted(async () => {
  if (!props.current || !props.entry.session_id) return
  try {
    list.value = tasksOf(await getTeamTasks(props.entry.session_id))
  } catch {
    failed.value = true
  }
})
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
