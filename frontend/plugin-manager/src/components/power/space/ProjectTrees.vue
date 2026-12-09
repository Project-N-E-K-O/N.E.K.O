<template>
  <section v-if="waiting.length || error || said || full" class="trees" data-testid="project-trees">
    <!-- How many worktrees the project has and may: once it is full, which ones hold the places. -->
    <template v-if="full">
      <p class="full" role="status" data-testid="trees-full">{{ t('power.trees.full', { used: trees.length, most }) }}</p>
      <p v-for="item in atWork" :key="item.id" class="muted" :data-tree-held="item.id">
        · {{ [item.session_name, item.title].filter(Boolean).join(' · ') || item.id }} · {{ stateWords(item.state) }}
      </p>
    </template>
    <template v-if="waiting.length">
      <h4>{{ t('power.trees.waiting', { count: waiting.length }) }}</h4>
      <p class="muted">{{ t('power.trees.waitingHint') }}</p>
    </template>
    <!-- What came of the last thing the user did to one that is not listed any more: one that is says it itself. -->
    <p v-if="said" class="said" role="status" data-testid="trees-said">{{ said }}<a v-if="saidPrUrl" :href="saidPrUrl" target="_blank" rel="noopener noreferrer" class="pr-link" data-testid="trees-said-pr-link">{{ saidPrUrl }}</a></p>
    <p v-if="error" class="error" role="alert" data-testid="trees-error">{{ error }}</p>
    <TreeActions
      v-for="item in waiting"
      :key="item.id"
      :tree="item"
      :title="[item.session_name, item.title].filter(Boolean).join(' · ')"
      @changed="(tree, what, prUrl) => changed(item.session_id, tree, what, prUrl)"
      @delivering="onDelivering"
    />
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getLanding, listWorktrees } from '@/api/console'
import type { Worktree } from '@/api/console'
import { describeConsoleError } from '../powerFormat'
import TreeActions from './TreeActions.vue'

/**
 * What the familiars of a project changed in worktrees of their own and left for the user to decide
 * on. Listed apart from the familiars: one that has not been at work for a while is not on the board,
 * and what it left is here all the same.
 */
const props = defineProps<{
  project: string
  /** Changes whenever the board moved: read again then. */
  refresh?: string
}>()
const emit = defineEmits<{ prDelivered: [sessionId: string] }>()
const { t, te } = useI18n()
const trees = ref<Worktree[]>([])
const error = ref('')
// What came of the last thing done to one, and which one.
const last = ref({ tree: '', said: '', prUrl: '' })
const said = computed(() => (waiting.value.some(item => item.id === last.value.tree) ? '' : last.value.said))
const saidPrUrl = computed(() => (waiting.value.some(item => item.id === last.value.tree) ? '' : last.value.prUrl))
const deliveringIds = ref<string[]>([])
let turn = 0

const waiting = computed(() => trees.value.filter(item => (
  ['held', 'unlanded', 'kept', 'pr_open'].includes(item.state) || deliveringIds.value.includes(item.id)
)))
// How many a project may have; unknown until read (a service from before it says nothing of it).
const most = ref(0)
// Every one on record holds a place, those the user sees to included.
const full = computed(() => most.value > 0 && trees.value.length >= most.value)
const atWork = computed(() => trees.value.filter(item => !waiting.value.includes(item)))

function stateWords(state: string): string {
  const key = `power.trees.states.${state}`
  return te(key) ? t(key) : state
}

async function load() {
  const mine = ++turn
  try {
    const listed = (await listWorktrees(props.project)).worktrees
    if (mine !== turn) return
    trees.value = listed
    deliveringIds.value = deliveringIds.value.filter(id => listed.some(item => item.id === id))
    error.value = ''
  } catch (failure) {
    if (mine !== turn) return
    error.value = describeConsoleError(failure, t, te)
  }
}

function onDelivering(tree: string, active: boolean) {
  if (active) {
    if (!deliveringIds.value.includes(tree)) deliveringIds.value = [...deliveringIds.value, tree]
  } else {
    deliveringIds.value = deliveringIds.value.filter(id => id !== tree)
  }
}

function changed(sessionId: string | null, tree: string, what: string, prUrl = '') {
  last.value = { tree, said: what, prUrl }
  if (sessionId && prUrl) emit('prDelivered', sessionId)
  void load()
}

watch(() => props.project, () => {
  trees.value = []
  deliveringIds.value = []
  last.value = { tree: '', said: '', prUrl: '' }
  void load()
}, { immediate: true })
watch(() => props.refresh, () => void load())
// A PR can belong to a familiar that the board no longer shows.
watch(() => trees.value.some(tree => (
  tree.state === 'pr_open' || (tree.pr_url && ['active', 'landing', 'resolving'].includes(tree.state))
)), (trackingPr, _, onCleanup) => {
  if (!trackingPr) return
  const timer = window.setInterval(() => void load(), 15000)
  onCleanup(() => window.clearInterval(timer))
})
// Read once: it is no setting the user changes.
void (async () => {
  try {
    most.value = (await getLanding()).worktrees_per_project ?? 0
  } catch {
    // Not said: the list is shown without how many it may hold.
  }
})()
defineExpose({ load })
</script>

<style scoped>
.trees { margin-bottom: 14px; }
h4 { margin: 0 0 2px; font-size: var(--nk-fs-sm); font-weight: 500; }
.muted { margin: 0; color: var(--nk-ink-2); font-size: var(--nk-fs-xs); line-height: 1.6; }
.full { margin: 0 0 4px; font-size: var(--nk-fs-sm); color: var(--nk-warn); }
.said { margin: 4px 0 0; font-size: var(--nk-fs-xs); color: var(--nk-ok); }
.pr-link { margin-left: 6px; color: var(--nk-primary-ink); word-break: break-all; }
.error { margin: 6px 0 0; color: var(--nk-danger); font-size: var(--nk-fs-xs); }
</style>
