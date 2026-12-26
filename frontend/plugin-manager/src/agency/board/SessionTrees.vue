<template>
  <div v-if="trees.length || pullRequest || failed || lost" class="strees">
    <p v-if="lost" class="strees__lost" role="status" data-testid="trees-lost"><span>{{ describeConsoleError(lost, tt, te) }}</span><button type="button" class="nk-btn nk-btn--secondary nk-btn--sm" :disabled="loading" @click="read"><span>{{ t('board.usage.again') }}</span></button></p>
    <FamiliarPullRequest v-if="pullRequest || failed" :pull-request="pullRequest" :loading="loading" :failed="failed" @refresh="read" />
    <TreeActions v-for="tree in trees" :key="tree.id" :tree="tree" :title="tree.title" @changed="read" @delivering="onDelivering" />
  </div>
</template>

<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { useEventListener } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { getFamiliarPullRequest, listWorktrees } from '@/api/console'
import type { Worktree, WorktreePullRequest } from '@/api/console'
import { describeConsoleError } from '@/components/power/powerFormat'
import FamiliarPullRequest from '@/components/power/space/FamiliarPullRequest.vue'
import TreeActions from '@/components/power/space/TreeActions.vue'
import type { SessionRow } from '../journal/types'
import { useWords } from '../words'

/** What it changed in a copy of its own and left for the user to decide on: the same parts as the console has for it. */
const props = defineProps<{ row: SessionRow }>()
const { t } = useWords()
const { t: tt, te } = useI18n()
const trees = shallowRef<Worktree[]>([])
const pullRequest = shallowRef<WorktreePullRequest | null>(null)
const loading = ref(false)
const failed = ref(false)
const unread = shallowRef<unknown>(null)
/** Of one that left no copy there is nothing to miss. */
const lost = computed(() => (props.row.tree ? unread.value : null))
const WAITS = new Set(['held', 'unlanded', 'kept', 'pr_open'])
/** Those the user is asked about, or has something under way with: at work on one, the host has it stand otherwise, or no more. It stays until that is over. */
const held = new Set<string>()
function onDelivering(tree: string, active: boolean) {
  if (active) held.add(tree)
  else if (held.delete(tree)) void read()
}
let asked = 0
async function read() {
  const mine = ++asked
  loading.value = true
  const [found, request] = await Promise.allSettled([listWorktrees(props.row.project), getFamiliarPullRequest(props.row.id)])
  if (mine !== asked) return
  if (found.status === 'fulfilled') {
    const kept = trees.value.filter((tree) => held.has(tree.id))
    trees.value = [...kept, ...found.value.worktrees.filter((tree) => tree.session_id === props.row.id && !held.has(tree.id) && WAITS.has(tree.state))]
  }
  unread.value = found.status === 'rejected' ? found.reason : null
  if (request.status === 'fulfilled') pullRequest.value = request.value.pull_request
  failed.value = request.status === 'rejected'
  loading.value = false
}
watch(() => props.row.tree, read, { immediate: true })
// Its row tells of one copy. What became of another in the console's window is seen when the user comes back to this one.
useEventListener(window, 'focus', () => void read())
</script>

<style scoped>
.strees { display: grid; row-gap: 12px; }
.strees__lost { display: flex; align-items: center; gap: 16px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
/* The console has them stand on their own; here the grid keeps them apart. */
.strees > :deep(*) { margin: 0; }
</style>
