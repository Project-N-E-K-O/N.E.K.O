<template>
  <section class="activity-pane nk-card" data-testid="activity-pane">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <header class="activity-pane__head">
      <p class="activity-pane__hint">{{ t('power.activity.hint') }}</p>
    </header>
    <div class="activity-pane__stream">
      <ActivityFeed :entries="entries" :current="null" :name-of="nameOf" :team-now="teamNow" :loading="loading" @pick="() => {}" />
    </div>
    <footer v-if="(!whole && !dropped && wholeFits && entries.length) || dropped || !wholeFits" class="activity-pane__foot">
      <el-button v-if="!whole && !dropped && wholeFits && entries.length" size="small" data-testid="activity-whole" @click="fromBeginning">
        {{ t('power.colony.fromBeginning') }}
      </el-button>
      <!-- More happened than is held: reading from the beginning would end with the same latest ones. -->
      <p v-else-if="dropped || !wholeFits" class="activity-pane__cap" data-testid="activity-capped">{{ t('power.activity.onlyLatest', { count: KEPT_ENTRIES }) }}</p>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getProjectBoard } from '@/api/console'
import type { BoardCard } from '@/api/console'
import ActivityFeed from '../colony/ActivityFeed.vue'
import { ghostsOf } from '../colony/activity'
import { KEPT_ENTRIES, useTimeline } from '../colony/useTimeline'
import { describeConsoleError, familiarName } from '../powerFormat'

/** What happened among the familiars of one project, or with `project` null among all of them. */
const props = defineProps<{ project: string | null }>()
const { t, te } = useI18n()
// Of one project all there is, from its beginning: its own history is what is looked for here, and reading
// it took a tenth of a second on a ledger of three hundred thousand events. Of all of them, the last stretch.
const { entries, loading, error, whole, dropped, wholeFits, fromBeginning } = useTimeline(
  () => props.project, failure => describeConsoleError(failure, t, te), () => props.project !== null,
)
const cards = ref<BoardCard[]>([])
let turn = 0

const names = computed(() => {
  const made = new Map(cards.value.map(card => [card.id, familiarName(card, t, te)]))
  // Whoever took part and is not on the board any more is named as the entries name it.
  for (const ghost of ghostsOf(entries.value, new Set(made.keys()))) if (ghost.name) made.set(ghost.id, ghost.name)
  return made
})
const nameOf = (sessionId: string | null | undefined) => names.value.get(sessionId ?? '') || t('power.activity.someone')
// The commission a leader is at now, as the board has it: the list its team shares is that one's.
const teamNow = (sessionId: string | null | undefined) => cards.value.find(card => card.id === sessionId)?.commission?.id ?? null

/**
 * The names are read with the board, again whenever something new happened: a familiar may have
 * joined. That is with every page that brought something, also once as many entries are held as
 * are kept and their number stays the same: what is watched is made anew each time they change.
 */
async function readNames() {
  const mine = ++turn
  try {
    const board = await getProjectBoard(props.project)
    if (mine !== turn) return
    cards.value = props.project === null
      ? [
          ...(board.projects ?? []).flatMap(project => project.members),
          ...(board.loose ?? []),
          ...(board.channels ?? []).map(item => item.card).filter((c): c is BoardCard => Boolean(c?.id)),
        ]
      : (board.projects ?? []).find(project => project.name === props.project)?.members ?? []
  } catch {
    // Named as the entries name them.
  }
}
watch(() => [props.project, entries.value.length], () => void readNames(), { immediate: true })
</script>

<style scoped>
.activity-pane {
  padding: var(--nk-s-5);
}

.activity-pane__head {
  padding-bottom: var(--nk-s-3);
  border-bottom: 1px solid var(--nk-line);
}

.activity-pane__hint {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
}

.activity-pane__stream {
  padding-top: var(--nk-s-3);
}

.activity-pane__stream :deep(.rows) {
  max-height: 440px;
}

.activity-pane__stream :deep(.row) {
  position: relative;
  padding-left: var(--nk-s-5);
  border-top: 0;
}

.activity-pane__stream :deep(.row)::before {
  content: "";
  position: absolute;
  left: 7px;
  top: 0;
  bottom: 0;
  width: 1px;
  background: var(--nk-line);
}

.activity-pane__stream :deep(.row:first-child)::before {
  top: 18px;
}

.activity-pane__stream :deep(.row:last-child)::before {
  bottom: auto;
  height: 18px;
}

.activity-pane__stream :deep(.row:only-child)::before {
  display: none;
}

.activity-pane__stream :deep(.row)::after {
  content: "";
  position: absolute;
  left: 4px;
  top: 14px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--nk-surface-solid);
  border: 1.5px solid var(--nk-primary);
  box-sizing: border-box;
}

.activity-pane__stream :deep(.row-line) {
  padding: 2px 0;
}

.activity-pane__stream :deep(.pick) {
  align-items: baseline;
  gap: var(--nk-s-3);
  padding: var(--nk-s-2) var(--nk-s-3);
  border-radius: var(--nk-r-row);
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.activity-pane__stream :deep(.pick time) {
  width: 48px;
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-3);
}

.activity-pane__stream :deep(.line) {
  color: var(--nk-ink);
  line-height: 1.6;
}

.activity-pane__stream :deep(.pick:hover) {
  background: var(--nk-primary-soft);
}

.activity-pane__foot {
  margin-top: var(--nk-s-3);
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.activity-pane__cap {
  margin: 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.5;
}

.block {
  margin-bottom: var(--nk-s-3);
}

@media (max-width: 768px) {
  .activity-pane {
    padding: var(--nk-s-4);
  }
}

@media (prefers-reduced-motion: reduce) {
  .activity-pane__stream :deep(.pick) {
    transition: none;
  }
}
</style>
