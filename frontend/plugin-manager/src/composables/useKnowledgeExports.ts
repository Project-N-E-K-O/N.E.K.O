/**
 * The packs exported as files, and publishing one of them to the market: one instance for the whole
 * knowledge page, shared by the list on the packs tab and the one in a pack's drawer. A deletion the
 * server confirmed stays gone in both while polling catches up, and a publication whose outcome is
 * not known keeps its frozen request wherever it is tried again.
 */
import { computed, inject, provide, reactive, ref, watch, type InjectionKey } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { createKnowledgePublicationId, knowledgeApi, knowledgeFailureReason, type KnowledgePackJob } from '@/api/knowledge'
import { formatKnowledgeTime } from '@/utils/knowledgeDisplay'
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
  // Keep uncertain requests per immutable artifact, even after opening another form.
  const publicationRequests = new Map<string, { id: string; title: string; description: string }>()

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

  function checkPublicationAuth() {
    if (authCheck.value !== 'loading') void loadMarketAuthStatus()
  }

  function preparePublication(job: KnowledgePackJob) {
    if (!job.result || deleting.value === job.job_id) return
    const frozen = publicationRequests.get(job.result.artifact_id)
    publicationJob.value = job
    publicationId = frozen?.id ?? createKnowledgePublicationId()
    // Count Unicode code points like the market contract, preserving surrogate pairs.
    publicationTitle.value = frozen?.title ?? Array.from(job.result.name || packName(job.pack_id) || job.pack_id).slice(0, 120).join('')
    publicationDescription.value = frozen?.description ?? ''
    publicationStarted.value = Boolean(frozen)
    publicationConfirmed.value = false
    publicationOpen.value = true
    void checkPublicationAuth()
  }

  async function publish() {
    const job = publicationJob.value
    if (!job?.result || !publicationMarketReady.value || !publicationConfirmed.value || publishing.value || !publicationTitle.value.trim()) return
    const accountGeneration = marketAccountGeneration
    publishing.value = true
    publicationStarted.value = true
    const frozen = publicationRequests.get(job.result.artifact_id) ?? {
      id: publicationId, title: publicationTitle.value.trim(), description: publicationDescription.value,
    }
    publicationRequests.set(job.result.artifact_id, frozen)
    try {
      // A retry reuses the frozen artifact, payload and UUID after a response loss.
      // Credentials remain in the existing plugin bridge, never in this form.
      await knowledgeApi.publish({
        pack_id: job.pack_id, artifact_id: job.result.artifact_id, publish_confirmed: true,
        client_request_id: frozen.id, title: frozen.title, description: frozen.description,
      })
      ElMessage.success(t('knowledge.publishSucceeded'))
      publicationOpen.value = false
    } catch (error) {
      if (knowledgeFailureReason(error) === 'market_auth_required') {
        // An account change already triggered a status check for the new session.
        if (accountGeneration !== marketAccountGeneration) return
        marketAuth.value = { authenticated: false }
        publicationConfirmed.value = false
      } else failure(error)
    }
    finally { publishing.value = false }
  }

  return reactive({
    finished, ofPack, nameOf,
    downloading, deleting, download, remove, inPublication,
    publicationOpen, publicationJob, publicationTitle, publicationDescription, publicationConfirmed, publicationStarted,
    publicationMarketReady, publicationNeedsLogin, publishing, authCheck, marketAuthBusy, marketAuthStateMessageKey,
    preparePublication, checkPublicationAuth, startMarketLogin, publish,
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
