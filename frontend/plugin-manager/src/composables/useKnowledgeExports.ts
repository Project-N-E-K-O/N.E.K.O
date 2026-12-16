/**
 * The packs exported as files, and publishing one of them to the market: one instance for the whole
 * knowledge page, shared by the list on the packs tab and the one in a pack's drawer. A deletion the
 * server confirmed stays gone in both while polling catches up, and a publication whose outcome is
 * not known keeps its frozen request wherever it is tried again.
 */
import { computed, inject, provide, reactive, ref, watch, type InjectionKey } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { createKnowledgePublicationId, knowledgeApi, knowledgeFailureReason, type KnowledgePackJob, type PublicationTarget } from '@/api/knowledge'
import { formatKnowledgeTime } from '@/utils/knowledgeDisplay'
import { openExternalUrl } from '@/utils/openExternal'
import { useMarketAuth } from '@/composables/useMarketAuth'

interface ExportsOptions {
  jobs: () => readonly KnowledgePackJob[]
  /** An installed pack's name, for a job that carries none. */
  packName: (packId: string) => string | undefined
  /** The server's list of jobs changed. */
  updated: () => void
}

function createKnowledgeExports({ jobs, packName, updated }: ExportsOptions) {
  const { t } = useI18n()
  const downloading = ref('')
  const deleting = ref('')
  // A successful durable deletion must not reappear while parent polling catches up.
  const deletedExports = ref(new Set<string>())
  const publicationOpen = ref(false)
  const publicationJob = ref<KnowledgePackJob | null>(null)
  const publicationTitle = ref('')
  const publicationDescription = ref('')
  const publicationConfirmed = ref(false)
  const publicationStarted = ref(false)
  const publishing = ref(false)
  const { marketAuth, marketAuthBusy, marketAuthCheck: authCheck, marketAuthStateMessageKey,
    loadMarketAuthStatus, startMarketLogin, onExternalAccountChange } = useMarketAuth()
  const publicationMarketReady = computed(() => authCheck.value === 'ready' && marketAuth.value.authenticated && !marketAuthStateMessageKey.value)
  /** Signing in is what is missing (otherwise: asking again how the sign-in stands). */
  const publicationNeedsLogin = computed(() => authCheck.value === 'ready'
    && (!marketAuthStateMessageKey.value || marketAuth.value.market_state === 'token_rejected'))
  let marketAccountGeneration = 0
  let publicationId = ''
  const accountKey = computed(() => {
    const user = marketAuth.value.user
    return user?.auth_user_id ?? user?.ory_subject ?? user?.sub ?? user?.id ?? user?.username
  })
  // Keep uncertain requests per immutable artifact, even after opening another form.
  const publicationRequests = new Map<string, {
    account: string | number | undefined; id: string; title: string; description: string
    update?: { id: number; revision: number; submission_revision?: number; release_notes: string }
  }>()
  const targets = ref<PublicationTarget[]>([])
  // The market lists only published works. A new submission may still be in review.
  const createdWorks = new Map<string, number>()
  const creationKey = computed(() => JSON.stringify([accountKey.value, publicationJob.value?.result?.artifact_id]))
  const awaitingPublication = ref(false)
  const targetId = ref<number>()
  const alreadySubmitted = computed(() => targetId.value === 0 && awaitingPublication.value)
  const notes = ref('')
  const lookup = ref<'loading' | 'failed' | 'ready'>('loading')
  const target = computed(() => targets.value.find(item => item.id === targetId.value))
  const canSubmit = computed(() => lookup.value === 'ready' && !alreadySubmitted.value && (targetId.value === 0
    ? Boolean(publicationTitle.value.trim()) : Boolean(target.value && (!target.value.pending || publicationStarted.value))))
  let lookupId = 0
  async function findTargets() {
    const id = ++lookupId
    const job = publicationJob.value
    lookup.value = 'loading'
    targets.value = []
    targetId.value = undefined
    publicationConfirmed.value = false
    if (!publicationMarketReady.value || !publicationOpen.value || !job?.result) return
    try {
      const key = creationKey.value
      const createdId = createdWorks.get(key)
      const { items, can_resubmit } = await knowledgeApi.publicationTargets(job.pack_id, job.result, createdId)
      if (id !== lookupId) return
      targets.value = items
      if (can_resubmit || items.some(item => item.id === createdId)) createdWorks.delete(key)
      awaitingPublication.value = createdWorks.has(key)
      // The session may have changed while the dialog was closed. Do not display
      // another author's frozen text or lock a target they no longer own.
      let frozen = publicationRequests.get(job.result.artifact_id)
      if (frozen && (frozen.account !== accountKey.value || !accountKey.value
          || (frozen.update && !items.some(item => item.id === frozen?.update?.id)))) {
        publicationRequests.delete(job.result.artifact_id)
        frozen = undefined
      }
      publicationStarted.value = Boolean(frozen)
      if (frozen) {
        publicationId = frozen.id
        publicationTitle.value = frozen.title
        publicationDescription.value = frozen.description
      }
      targetId.value = frozen ? frozen.update?.id ?? 0 : items.length === 1 ? items[0]!.id : items.length ? undefined : 0
      notes.value = frozen?.update?.release_notes ?? ''
      lookup.value = 'ready'
    } catch (error) {
      if (id !== lookupId) return
      lookup.value = 'failed'
      if (knowledgeFailureReason(error) === 'market_auth_required') marketAuth.value = { authenticated: false }
    }
  }
  watch([publicationMarketReady, publicationOpen, publicationJob], findTargets)
  watch(targetId, () => { publicationConfirmed.value = false })

  // Retain old tasks on disk without exposing a retired JSON artifact's download.
  const exportJobs = computed(() => jobs().filter(job => job.kind === 'pack_export'
    && !deletedExports.value.has(job.job_id)
    && (!job.result || job.result.format_version === 2)))
  /** Every finished export, its pack still installed or not. */
  const finished = computed(() => exportJobs.value.filter(job => job.state === 'active' && Boolean(job.result?.artifact_id)))
  const ofPack = (packId: string | undefined) => exportJobs.value.filter(job => job.pack_id === packId)
  /** Opaque task/release identities remain protocol metadata, never titles. */
  const nameOf = (job: KnowledgePackJob | null) => (job && (job.result?.name || packName(job.pack_id))) || t('knowledge.pack')

  watch(publicationOpen, (open, _, onCleanup) => {
    if (!open) return
    onCleanup(onExternalAccountChange(() => {
      marketAccountGeneration += 1
      publicationRequests.clear()
      publicationStarted.value = false
      publicationId = createKnowledgePublicationId()
      if (publicationJob.value) resetText(publicationJob.value)
      targetId.value = undefined
      notes.value = ''
      publicationConfirmed.value = false
      void loadMarketAuthStatus()
    }))
  })

  function failure(error: unknown) { ElMessage.error(t(`knowledge.reasons.${knowledgeFailureReason(error)}`)) }

  async function download(job: KnowledgePackJob) {
    if (!job.result || downloading.value || deleting.value === job.job_id) return
    downloading.value = job.job_id
    try {
      const { blob, filename } = await knowledgeApi.artifact(job.result.artifact_id)
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      // The response names the immutable artifact, including older exports whose
      // task records still contain internal identifiers in their old filenames.
      link.download = filename || job.result.filename
      link.click()
      // Let the browser start reading before releasing the local object URL.
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (error) { failure(error) }
    finally { downloading.value = '' }
  }

  /** The publication form holds on to its artifact. */
  const inPublication = (job: KnowledgePackJob) => publicationOpen.value && publicationJob.value?.job_id === job.job_id

  async function remove(job: KnowledgePackJob) {
    if (job.state !== 'active' || !job.result?.artifact_id || deleting.value || downloading.value === job.job_id
      || publishing.value || inPublication(job)) return
    // Reserve this row before confirmation to prevent duplicate dialogs/actions.
    deleting.value = job.job_id
    try {
      try {
        await ElMessageBox.confirm(t('knowledge.deleteExportConfirm', {
          name: nameOf(job), time: formatKnowledgeTime(job.created_at, true),
        }), t('knowledge.deleteExportTitle'), {
          type: 'warning', confirmButtonText: t('knowledge.deleteExport'), cancelButtonText: t('common.cancel'),
        })
      } catch { return }
      const result = await knowledgeApi.deleteExport({ job_id: job.job_id })
      deletedExports.value.add(job.job_id)
      ElMessage.success(t(result.artifact_retained ? 'knowledge.exportDeletedRetained' : 'knowledge.exportDeleted'))
      updated()
    } catch (error) { failure(error) }
    finally { deleting.value = '' }
  }

  function openPendingUpdate() {
    const base = marketAuth.value.market_web_url
    if (!target.value?.pending || !base) {
      ElMessage.error(t('knowledge.marketUnavailable'))
      return
    }
    // Use the existing author editor. The market owns withdrawal and its permission check.
    openExternalUrl(`${base.replace(/\/+$/, '')}/#/shares/${target.value.id}/edit?kind=knowledge`)
  }

  function checkPublicationAuth() {
    if (authCheck.value !== 'loading') void loadMarketAuthStatus()
  }

  function resetText(job: KnowledgePackJob) {
    publicationTitle.value = Array.from(job.result?.name || packName(job.pack_id) || job.pack_id).slice(0, 120).join('')
    publicationDescription.value = ''
    notes.value = ''
  }

  function preparePublication(job: KnowledgePackJob) {
    if (!job.result || deleting.value === job.job_id) return
    publicationJob.value = job
    publicationId = createKnowledgePublicationId()
    resetText(job)
    publicationStarted.value = false
    publicationConfirmed.value = false
    publicationOpen.value = true
    void checkPublicationAuth()
  }

  async function publish() {
    const job = publicationJob.value
    if (!job?.result || !publicationMarketReady.value || !publicationConfirmed.value || publishing.value || !canSubmit.value) return
    const accountGeneration = marketAccountGeneration
    const key = creationKey.value
    publishing.value = true
    publicationStarted.value = true
    const frozen = publicationRequests.get(job.result.artifact_id) ?? {
      account: accountKey.value, id: publicationId,
      // The new-work fields are hidden when updating an existing listing.
      title: target.value ? Array.from(target.value.title.trim()).slice(0, 120).join('') : publicationTitle.value.trim(),
      description: target.value ? '' : publicationDescription.value,
      update: target.value ? { id: target.value.id, revision: target.value.revision,
        submission_revision: target.value.submission_revision, release_notes: notes.value.trim() } : undefined,
    }
    publicationRequests.set(job.result.artifact_id, frozen)
    try {
      // A retry reuses the frozen artifact, payload and UUID after a response loss.
      // Credentials remain in the existing plugin bridge, never in this form.
      const { share } = await knowledgeApi.publish({
        pack_id: job.pack_id, artifact_id: job.result.artifact_id, publish_confirmed: true,
        ...(frozen.update ? { update: frozen.update } : {}),
        client_request_id: frozen.id, title: frozen.title, description: frozen.description,
      })
      if (!frozen.update) createdWorks.set(key, share.id)
      publicationRequests.delete(job.result.artifact_id)
      ElMessage.success(t('knowledge.publishSucceeded'))
      publicationOpen.value = false
    } catch (error) {
      const reason = knowledgeFailureReason(error)
      if (['invalid_request', 'share_knowledge_unchanged', 'market_update_conflict'].includes(reason)) {
        publicationRequests.delete(job.result.artifact_id)
        publicationStarted.value = false
        publicationConfirmed.value = false
        publicationId = createKnowledgePublicationId()
        if (reason !== 'invalid_request') void findTargets()
      }
      if (reason === 'market_auth_required') {
        // An account change already triggered a status check for the new session.
        if (accountGeneration !== marketAccountGeneration) return
        marketAuth.value = { authenticated: false }
        publicationConfirmed.value = false
      } else failure(error)
    }
    finally { publishing.value = false }
  }

  return reactive({
    finished, ofPack, nameOf, targets, target, targetId, notes, lookup, canSubmit, findTargets, alreadySubmitted,
    downloading, deleting, download, remove, inPublication,
    publicationOpen, publicationJob, publicationTitle, publicationDescription, publicationConfirmed, publicationStarted,
    publicationMarketReady, publicationNeedsLogin, publishing, authCheck, marketAuthBusy, marketAuthStateMessageKey,
    preparePublication, checkPublicationAuth, startMarketLogin, publish, openPendingUpdate,
  })
}

export type KnowledgeExports = ReturnType<typeof createKnowledgeExports>
const KNOWLEDGE_EXPORTS: InjectionKey<KnowledgeExports> = Symbol('knowledge exports')

/** The page makes the one instance its lists and the publication form share. */
export function provideKnowledgeExports(options: ExportsOptions): KnowledgeExports {
  const exports = createKnowledgeExports(options)
  provide(KNOWLEDGE_EXPORTS, exports)
  return exports
}

export function useKnowledgeExports(): KnowledgeExports {
  const exports = inject(KNOWLEDGE_EXPORTS)
  if (!exports) throw new Error('useKnowledgeExports: nothing provided')
  return exports
}
