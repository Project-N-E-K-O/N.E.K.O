<template>
  <div class="tree nk-accent-card" :class="treeToneClass" :data-tree="tree.id" :data-tree-state="tree.state" data-testid="tree-actions">
    <p class="state">
      <strong class="state__label">{{ stateWords }}</strong>
      <template v-if="reasonWords"><span class="meta-sep" aria-hidden="true"> · </span><span class="state__reason">{{ reasonWords }}</span></template>
    </p>
    <p v-if="title" class="muted tree__title">{{ title }}</p>
    <p v-if="tree.conflicts.length" class="muted path" data-testid="tree-conflicts">
      {{ t(skipped ? 'power.trees.skippedFiles' : 'power.trees.conflicts', { files: tree.conflicts.slice(0, CONFLICTS_SHOWN).join(', ') }) }}
      <template v-if="tree.conflicts.length > CONFLICTS_SHOWN">{{ t('power.trees.conflictsMore', { count: tree.conflicts.length - CONFLICTS_SHOWN }) }}</template>
    </p>
    <p class="muted path" data-testid="tree-path">{{ t('power.trees.where', { path: tree.workdir || tree.path }) }}</p>

    <div v-if="decides" class="buttons">
      <!-- What was not carried over is not carried over by trying again either. -->
      <el-button v-if="!skipped && !tree.pr_target" type="primary" plain size="small" :loading="busy === 'land'" :disabled="busy !== ''" data-testid="tree-land" @click="land">
        {{ retries ? t('power.trees.retry') : t('power.trees.land') }}
      </el-button>
      <el-button v-if="canGitDeliver && !tree.pr_target" size="small" :disabled="busy !== ''" data-testid="tree-land-branch" @click="openDeliver('branch')">
        {{ t('power.trees.deliverBranch') }}
      </el-button>
      <el-button v-if="canGitDeliver" size="small" :type="tree.pr_target ? 'primary' : undefined" :plain="Boolean(tree.pr_target)" :disabled="busy !== ''" data-testid="tree-land-pr" @click="openDeliver(updatesPr ? 'update_pr' : 'pr')">
        {{ t(updatesPr ? 'power.trees.updatePr' : tree.pr_target ? 'power.trees.createDraftPr' : 'power.trees.deliverPr') }}
      </el-button>
      <el-button v-if="tree.pr_asked && !skipped" size="small" :disabled="busy !== ''" data-testid="tree-land-instead" @click="instead = true">{{ t('power.trees.land') }}</el-button>
      <!-- Where there is not room for all in one line these go to the next together: none is left there by itself. -->
      <span class="buttons__rest">
        <el-button size="small" :loading="busy === 'open'" :disabled="busy !== ''" data-testid="tree-open" @click="open">{{ t('power.trees.open') }}</el-button>
        <el-button
          v-if="tree.state !== 'kept'" size="small" :loading="busy === 'keep'" :disabled="busy !== ''" data-testid="tree-keep" @click="keep"
        >{{ t('power.trees.keep') }}</el-button>
        <el-button class="btn-discard" type="danger" size="small" :disabled="busy !== ''" data-testid="tree-discard" @click="discarding = true">{{ t('power.trees.discard') }}</el-button>
      </span>
    </div>
    <div v-else-if="tree.state === 'pr_open'" class="buttons">
      <el-button
        v-if="canRepair" type="primary" plain size="small"
        :loading="busy === 'repair'" :disabled="busy !== ''" data-testid="tree-repair-pr" @click="repair"
      >{{ t('power.trees.repairPr') }}</el-button>
      <el-button
        v-if="tree.pr_target && tree.pr_url" plain size="small"
        :type="tree.pr_auto_repair ? 'primary' : undefined" :aria-pressed="tree.pr_auto_repair ?? false"
        :title="t('power.trees.prAutoRepairHint')" :loading="busy === 'auto-repair'" :disabled="busy !== ''"
        data-testid="tree-auto-repair-pr" @click="toggleAutoRepair"
      >{{ t('power.trees.prAutoRepair') }}</el-button>
      <el-button size="small" :loading="busy === 'open'" :disabled="busy !== ''" data-testid="tree-open" @click="open">{{ t('power.trees.open') }}</el-button>
      <el-button size="small" :loading="busy === 'keep'" :disabled="busy !== ''" data-testid="tree-stop-pr-waiting" @click="keep">
        {{ t('power.trees.stopPrWaiting') }}
      </el-button>
    </div>
    <p v-if="note || prLink" class="muted" :role="note ? 'status' : undefined" data-testid="tree-note">
      {{ note }}<a v-if="prLink" :href="prLink" target="_blank" rel="noopener noreferrer" class="pr-link" data-testid="tree-pr-link">{{ prLink }}</a>
    </p>
    <p v-if="error" class="error" role="alert" data-testid="tree-error">{{ error }}</p>

    <el-dialog v-model="delivering" :title="t(deliverTitle)" width="480px" append-to-body>
      <p v-if="deliverMode === 'update_pr'" class="muted">
        <a :href="prLink" target="_blank" rel="noopener noreferrer" class="pr-link">{{ prLink }}</a>
      </p>
      <p v-else-if="tree.pr_target" class="muted path" data-testid="tree-pr-destination">
        {{ t('power.trees.prDestination', { ...tree.pr_target, branch: `nekopower/${tree.id}` }) }}
      </p>
      <el-form v-if="deliverMode !== 'update_pr'" label-position="top" @submit.prevent>
        <el-form-item v-if="!tree.pr_target" :label="t('power.trees.branchName')">
          <el-input v-model="deliverForm.branch" class="mono-input" :placeholder="t('power.trees.branchPlaceholder')" data-testid="tree-deliver-branch" />
        </el-form-item>
        <el-form-item v-if="deliverMode === 'branch'" :label="t('power.trees.commitMessage')">
          <el-input v-model="deliverForm.message" :placeholder="title || ''" data-testid="tree-deliver-message" />
        </el-form-item>
        <template v-else>
          <el-form-item :label="t('power.trees.prTitle')">
            <el-input v-model="deliverForm.prTitle" data-testid="tree-deliver-pr-title" />
          </el-form-item>
          <el-form-item :label="t('power.trees.prBody')">
            <el-input v-model="deliverForm.prBody" type="textarea" :autosize="{ minRows: 3, maxRows: 8 }" data-testid="tree-deliver-pr-body" />
          </el-form-item>
          <el-checkbox v-if="!tree.pr_target" v-model="deliverForm.draft">{{ t('power.trees.prDraft') }}</el-checkbox>
        </template>
      </el-form>
      <p v-if="deliverError" class="error">{{ deliverError }}</p>
      <template #footer>
        <el-button text @click="delivering = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="busy === 'deliver'" data-testid="tree-deliver-confirm" @click="submitDeliver">
          {{ t(deliverButton) }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="instead" :title="t('power.trees.landInsteadTitle')" width="460px" append-to-body>
      <p class="dialog-target">{{ title || tree.id }}</p>
      <p class="muted">{{ t('power.trees.landInsteadText', { path: writtenTo }) }}</p>
      <template #footer>
        <el-button text @click="instead = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="busy === 'land'" data-testid="tree-land-instead-confirm" @click="landInstead">{{ t('power.trees.landInsteadConfirm') }}</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="discarding" :title="t('power.trees.discardTitle')" width="460px" append-to-body>
      <p class="dialog-target">{{ title || tree.id }}</p>
      <p class="muted path">{{ t('power.trees.discardText', { path: tree.workdir || tree.path }) }}</p>
      <p v-if="skipped" class="warn" data-testid="tree-discard-skipped">{{ t('power.trees.discardSkipped', { files: tree.conflicts.join(', ') }) }}</p>
      <template #footer>
        <el-button text @click="discarding = false">{{ t('common.cancel') }}</el-button>
        <el-button type="danger" :loading="busy === 'discard'" data-testid="tree-discard-confirm" @click="discard">{{ t('power.trees.discard') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  consoleErrorCode, discardWorktree, keepWorktree, landWorktree, openWorktree, repairWorktreePr, setWorktreePrAutoRepair,
} from '@/api/console'
import type { BoardTree, LandWorktreePayload, Landing, Worktree } from '@/api/console'
import { describeConsoleError } from '../powerFormat'

/**
 * Where what a familiar changed in a git worktree of its own stands, and what the user can do
 * about it once it waits for them: have it merged into the project's directory (once more), let it
 * go, look at it, or see to it themselves.
 */
const props = defineProps<{ tree: BoardTree | Worktree; title?: string }>()
// What came of it is passed on as well: once it is merged or let go, this one is not shown any more.
const emit = defineEmits<{ changed: [tree: string, said: string, prUrl?: string]; delivering: [tree: string, active: boolean] }>()
const { t, te } = useI18n()
const busy = ref('')
const note = ref('')
const prUrl = ref('')
const prLink = computed(() => {
  const reviewingUrl = props.tree.pr_url
  return prUrl.value || (reviewingUrl && /^https?:\/\//i.test(reviewingUrl) ? reviewingUrl : '')
})
const error = ref('')
const discarding = ref(false)
/** Asked whether to merge what its familiar wanted a pull request of. */
const instead = ref(false)
/**
 * Something is asked about it, or was asked of the host and is not answered yet, also where the dialog was put away
 * meanwhile. How the host has it stand changes on the way: whoever lists this keeps it until that is over, or what came of it is lost.
 */
const inHand = computed(() => delivering.value || instead.value || discarding.value || busy.value !== '')
const delivering = ref(false)
const deliverMode = ref<'branch' | 'pr' | 'update_pr'>('branch')
const deliverTitle = computed(() => ({
  branch: 'power.trees.deliverBranchTitle',
  pr: 'power.trees.deliverPrTitle',
  update_pr: 'power.trees.confirmPrUpdate',
})[deliverMode.value])
const deliverButton = computed(() => ({
  branch: 'power.trees.deliverBranch',
  pr: props.tree.pr_target ? 'power.trees.createDraftPr' : 'power.trees.deliverPr',
  update_pr: 'power.trees.updatePr',
})[deliverMode.value])
const deliverError = ref('')
const deliverForm = reactive({ branch: '', message: '', prTitle: '', prBody: '', draft: true })
const CONFLICTS_SHOWN = 5

// Merging once more is trying again, but for one an inspector did not pass: the host merges that
// one without another inspection, which is merging it as the user says.
// What was merged landed but for files that are never carried over, which stay in it (`conflicts` names them).
// One the user sees to keeps the reason of its last landing that did not take: the same holds then.
const skipped = computed(() => ['unlanded', 'kept'].includes(props.tree.state) && props.tree.reason === 'skipped')
const retries = computed(() => props.tree.state === 'unlanded' && props.tree.reason !== 'inspection')
/** The states the user decides on; in the others it is at work. */
const decides = computed(() => ['held', 'unlanded', 'kept'].includes(props.tree.state))
/** Branch / PR delivery only applies to real git worktrees, not non-git directory copies. */
const canGitDeliver = computed(() => !skipped.value && props.tree.kind !== 'copy')
const updatesPr = computed(() => Boolean(props.tree.pr_target && props.tree.pr_url) && props.tree.state !== 'kept')
const canRepair = computed(() => ['pr_checks_failed', 'pr_review_feedback'].includes(props.tree.reason))
const stateWords = computed(() => {
  if (props.tree.state === 'pr_open' && canRepair.value) return t(`power.trees.reasons.${props.tree.reason}`)
  if (props.tree.pr_target && props.tree.state === 'held') {
    return t(updatesPr.value ? 'power.trees.confirmPrUpdate' : 'power.trees.reasons.pr_approval')
  }
  const key = `power.trees.states.${props.tree.state}`
  return te(key) ? t(key) : props.tree.state
})
const reasonWords = computed(() => {
  // Of one at work there is no reason; of one the user is asked about first, the state says it.
  if (!decides.value || !props.tree.reason || ['ask', 'pr_approval'].includes(props.tree.reason)) return ''
  const key = `power.trees.reasons.${props.tree.reason}`
  return te(key) ? t(key) : props.tree.reason
})
const treeToneClass = computed(() => [
  `tree--${props.tree.state}`,
  ['unlanded', 'held'].includes(props.tree.state) ? 'nk-accent-card--warn' : '',
])

watch(() => props.tree.id, (nextId, prevId) => {
  if (prevId && prevId !== nextId && inHand.value) {
    emit('delivering', prevId, false)
  }
  note.value = ''
  prUrl.value = ''
  error.value = ''
  discarding.value = false
  instead.value = false
  delivering.value = false
})
watch(inHand, active => {
  emit('delivering', props.tree.id, active)
})

/** What came of landing it, in words. */
function landed(result: Landing, state: string, updatedPr = false): string {
  if (result.pr_url && /^https?:\/\//i.test(result.pr_url)) prUrl.value = result.pr_url
  if (result.status === 'landed' || result.status === 'unchanged') {
    const told: string[] = []
    if (result.pending_delivery) {
      told.push(t('power.trees.pendingDelivery', { branch: result.branch || '', detail: result.detail || '—' }))
    } else if (result.pr_url) {
      const key = updatedPr
        ? (result.status === 'unchanged' ? 'power.trees.prUnchanged' : 'power.trees.updatedPr')
        : 'power.trees.landedPr'
      told.push(t(key, { branch: result.branch || '' }))
    } else if (result.branch) {
      told.push(t('power.trees.landedBranch', { branch: result.branch, commit: (result.commit || '').slice(0, 8) }))
    } else {
      told.push(result.status === 'landed' ? t('power.trees.landed', { count: result.files.length + result.more }) : t('power.trees.unchanged'))
    }
    if (result.outside?.length) told.push(t('power.trees.outsideNote', { files: result.outside.join(', ') }))
    if (result.skipped?.length) told.push(t('power.trees.skippedNote', { files: result.skipped.join(', ') }))
    return told.join(' ')
  }
  if (result.status === 'conflict') {
    if (result.resolving) return t('power.trees.resolving')
    // One the user sees to never goes back to its familiar: what clashed is the user's to merge.
    return state === 'kept' ? t('power.trees.keptClashes') : t('power.trees.stillClashes')
  }
  const keptPaths = Array.isArray(result.kept_copies) ? result.kept_copies.join(', ') : (result.kept_copies ?? '')
  const kept = keptPaths ? ` ${t('power.trees.keptCopies', { paths: keptPaths })}` : ''
  return `${t('power.trees.failed', { detail: result.detail || '—' })}${kept}`
}

/**
 * Do one thing to the worktree shown, and say what came of it. Of that worktree: when another is
 * shown by the time the answer is in, nothing of it is said here, and whoever shows this is only
 * told to read anew.
 */
async function act(name: string, work: (tree: BoardTree | Worktree) => Promise<string>) {
  if (busy.value) return
  const tree = props.tree
  busy.value = name
  note.value = ''
  prUrl.value = ''
  error.value = ''
  let said = ''
  let failed = false
  let code: string | null = null
  try {
    said = await work(tree)
  } catch (failure) {
    failed = true
    code = consoleErrorCode(failure)
    said = describeConsoleError(failure, t, te)
  }
  const same = props.tree.id === tree.id
  if (same) {
    if (failed) error.value = said
    else note.value = said
  }
  // Gone, taken in hand elsewhere, at work again: what is shown is not how it stands.
  if (same && !failed && prUrl.value) emit('changed', tree.id, said, prUrl.value)
  else emit('changed', tree.id, same ? said : '')
  busy.value = ''
  return code
}

/** Where merging it writes: all of the repository, also where the project is a directory within that. */
const writtenTo = computed(() => {
  const { path, workdir, project_dir: project } = props.tree
  const plain = (text: string) => text.replace(/\\/g, '/').toLowerCase()
  const inside = workdir.slice(path.length)
  if (!inside || !plain(workdir).startsWith(`${plain(path)}/`) || !plain(project).endsWith(plain(inside))) return project
  const whole = project.slice(0, -inside.length)
  // The root of a drive, or of everything, is none without its separator.
  return /^([a-z]:)?$/i.test(whole) ? whole + project.charAt(whole.length) : whole
})
const land = () => act('land', async tree => landed(await landWorktree(tree.id), tree.state))
async function landInstead() {
  await act('land', async tree => landed(await landWorktree(tree.id, { strategy: 'working_files', instead_of_pr: true }), tree.state))
  instead.value = false
}
const keep = () => act('keep', async tree => { await keepWorktree(tree.id); return t('power.trees.keptNote') })
const open = () => act('open', async tree => { await openWorktree(tree.id); return '' })
const repair = () => act('repair', async tree => { await repairWorktreePr(tree.id); return t('power.trees.repairPrStarted') })
const toggleAutoRepair = () => act('auto-repair', async tree => {
  await setWorktreePrAutoRepair(tree.id, !tree.pr_auto_repair)
  return ''
})
function openDeliver(mode: 'branch' | 'pr' | 'update_pr') {
  deliverMode.value = mode
  deliverError.value = ''
  Object.assign(deliverForm, {
    branch: '',
    message: props.title || '',
    prTitle: props.title || '',
    prBody: '',
    draft: true,
  })
  delivering.value = true
}
async function submitDeliver() {
  deliverError.value = ''
  if (deliverMode.value === 'pr' && !deliverForm.prTitle.trim()) {
    deliverError.value = t('power.trees.prTitleRequired')
    return
  }
  const payload: LandWorktreePayload = {
    branch: {
      strategy: 'branch' as const,
      branch: deliverForm.branch.trim(),
      message: deliverForm.message.trim(),
    },
    pr: {
      strategy: 'pr' as const,
      title: deliverForm.prTitle.trim(),
      body: deliverForm.prBody.trim(),
      branch: deliverForm.branch.trim(),
      draft: deliverForm.draft,
      commit_message: deliverForm.message.trim(),
    },
    update_pr: { strategy: 'update_pr' as const },
  }[deliverMode.value]
  let outcome: Landing | null = null
  let summary = ''
  const code = await act('deliver', async tree => {
    outcome = await landWorktree(tree.id, payload)
    summary = landed(outcome, tree.state, payload.strategy === 'update_pr')
    return summary
  })
  if (code === 'pr_update_closed' || code === 'pr_update_merged') {
    delivering.value = false
    return
  }
  if (error.value) {
    deliverError.value = error.value
    return
  }
  const res = outcome as Landing | null
  if (!res || res.status === 'failed' || res.status === 'conflict' || res.pending_delivery) {
    deliverError.value = summary
    return
  }
  delivering.value = false
}
async function discard() {
  await act('discard', async tree => {
    const { removed } = await discardWorktree(tree.id)
    return removed ? t('power.trees.discarded') : t('power.trees.discardedLater')
  })
  discarding.value = false
}
</script>

<style scoped>
.tree {
  margin-top: var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-3) calc(var(--nk-s-4) + 3px);
  border-radius: var(--nk-r-ctl);
}

.state {
  margin: 0;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink);
  line-height: 1.5;
}

.state__label {
  font-weight: 500;
  color: var(--nk-ink);
}

.state__reason {
  color: var(--nk-ink-2);
}

.meta-sep {
  color: var(--nk-ink-3);
}

.tree__title {
  color: var(--nk-ink);
}

.muted {
  margin: var(--nk-s-1) 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.path {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
}

.buttons {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  margin-top: var(--nk-s-3);
}

.buttons__rest {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
}

.buttons .el-button + .el-button {
  margin-left: 0;
}

.btn-discard {
  margin-inline-start: auto;
}

.dialog-target {
  margin: 0 0 var(--nk-s-2);
  font: var(--nk-type-row);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.mono-input :deep(.el-input__inner) {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

.warn {
  margin: var(--nk-s-2) 0 0;
  font-size: var(--nk-fs-sm);
  color: var(--nk-danger);
  overflow-wrap: anywhere;
}

.error {
  margin: var(--nk-s-2) 0 0;
  color: var(--nk-danger);
  font: var(--nk-type-note);
}

.pr-link {
  margin-left: 6px;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-primary-ink);
  text-decoration: none;
  word-break: break-all;
}

.pr-link:hover {
  text-decoration: underline;
}
</style>
