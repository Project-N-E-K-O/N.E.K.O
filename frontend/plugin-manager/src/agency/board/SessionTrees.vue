<template>
  <div v-if="trees.length || pullRequest || failed" class="strees">
    <FamiliarPullRequest v-if="pullRequest || failed" :pull-request="pullRequest" :loading="loading" :failed="failed" @refresh="read" />
    <TreeActions v-for="tree in trees" :key="tree.id" :tree="tree" :title="tree.title" @changed="read" />
  </div>
</template>

<script setup lang="ts">
import { ref, shallowRef, watch } from 'vue'
import { useEventListener } from '@vueuse/core'
import { getFamiliarPullRequest, listWorktrees } from '@/api/console'
import type { Worktree, WorktreePullRequest } from '@/api/console'
import FamiliarPullRequest from '@/components/power/space/FamiliarPullRequest.vue'
import TreeActions from '@/components/power/space/TreeActions.vue'
import type { SessionRow } from '../journal/types'

/** What it changed in a copy of its own and left for the user to decide on: the same parts as the console has for it. */
const props = defineProps<{ row: SessionRow }>()
const trees = shallowRef<Worktree[]>([])
const pullRequest = shallowRef<WorktreePullRequest | null>(null)
const loading = ref(false)
const failed = ref(false)
const WAITS = new Set(['held', 'unlanded', 'kept', 'pr_open'])
let asked = 0
async function read() {
  const mine = ++asked
  loading.value = true
  const [found, request] = await Promise.allSettled([listWorktrees(props.row.project), getFamiliarPullRequest(props.row.id)])
  if (mine !== asked) return
  if (found.status === 'fulfilled') trees.value = found.value.worktrees.filter((tree) => tree.session_id === props.row.id && WAITS.has(tree.state))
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
/* The console has them stand on their own; here the grid keeps them apart. */
.strees > :deep(*) { margin: 0; }
</style>
