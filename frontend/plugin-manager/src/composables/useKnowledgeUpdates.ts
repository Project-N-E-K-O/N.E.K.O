import { computed, inject, onUnmounted, provide, reactive, ref, watch, type InjectionKey } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { knowledgeApi, createKnowledgePublicationId, type KnowledgePack, type KnowledgeUpdate } from '@/api/knowledge'

function createUpdates(packs: () => KnowledgePack[], blocked: () => boolean, refresh: (activated: boolean) => void) {
  const { t } = useI18n()
  const items = ref<KnowledgeUpdate[]>([])
  const visible = ref(false)
  const submitted = ref(false)
  const incomplete = ref(false)
  const shown = ref<KnowledgeUpdate[]>([])
  const selected = ref<string[]>([])
  const owner = createKnowledgePublicationId()
  let disposed = false
  // Only one catalogue request can be in flight. Keep changed keys even after a job settles.
  let changedDuringCheck: Set<string> | undefined
  let checking: ReturnType<typeof readUpdates> | undefined
  const manualRetry = ref(false)
  const claiming = ref(false)
  let automatic = false
  let acknowledged = false
  // Remember what actually opened even if Memory loses the write or its reply.
  const displayed = new Set<string>()
  const noticeKey = (row: KnowledgeUpdate) => JSON.stringify([row.pack_id, row.install_id, row.installed_sha256, row.release_number])
  let lastCheck = -Infinity
  const subscribed = computed(() => packs().some(p => p.subscription?.provider === 'plugin-market'))
  // Valid pack IDs include "constructor". Only own keys represent jobs.
  const running = ref<Record<string, string>>(Object.create(null))
  const failed = ref<Record<string, string>>(Object.create(null))
  const available = computed(() => items.value.filter(item => !running.value[item.pack_id] && packs().some(p =>
    !p.broken && p.pack_id === item.pack_id && p.subscription?.artifact_sha256 === item.installed_sha256)))
  const find = (key: string) => available.value.find(item => item.pack_id === key)
  const waiting = ref(false)
  const hidden = ref(document.hidden)
  function visibility() { hidden.value = document.hidden }
  document.addEventListener('visibilitychange', visibility)

  function open(rows: KnowledgeUpdate[], auto = false) {
    if (!rows.length || visible.value || disposed) return
    automatic = auto
    acknowledged = false
    shown.value = rows
    selected.value = rows.map(row => row.pack_id)
    visible.value = true
  }
  async function retry(key: string) {
    // The author may have published again since a failed download.
    if (manualRetry.value) return
    manualRetry.value = true
    try {
      const joined = Boolean(checking)
      let result = await check(true)
      if (disposed || !result) return
      const targetUnchecked = (r: NonNullable<typeof result>) =>
        Boolean(r.incomplete && (r.unchecked?.includes(key) ?? true))
      // The older check may have skipped this pack while its previous job was active.
      if (joined && !targetUnchecked(result) && !running.value[key] && !result.items.some(row => row.pack_id === key)) {
        result = await check(true)
      }
      // A failed follow-up leaves the last successful catalogue and its other notices intact.
      waiting.value = items.value.some(row => row.unread && row.pack_id !== key)
      if (disposed || !result) return
      if (!targetUnchecked(result) || result.items.some(row => row.pack_id === key)) {
        if (find(key)) open(available.value.filter(row => row.pack_id === key))
        else ElMessage.info(t('knowledge.reasons.market_update_conflict'))
      }
    } finally { manualRetry.value = false }
  }
  function manual(key?: string) {
    if (key && failed.value[key]) { void retry(key); return }
    waiting.value = false
    open(available.value.filter(item => !key || item.pack_id === key))
  }
  function release(rows: KnowledgeUpdate[]) {
    if (rows.length) return knowledgeApi.notices('release', owner, rows).catch(() => {})
  }
  function recordDisplay(action: 'shown' | 'manual', rows: KnowledgeUpdate[]) {
    void knowledgeApi.notices(action, owner, rows)
      .then(({ pack_ids }) => {
        for (const row of rows) if (pack_ids.includes(row.pack_id)) row.unread = false
      }).catch(() => { incomplete.value = true })
  }
  function opened() {
    if (!visible.value || disposed || acknowledged) return
    if (automatic && (document.hidden || blocked())) { close(); waiting.value = true; return }
    acknowledged = true
    for (const row of shown.value) displayed.add(noticeKey(row))
    recordDisplay(automatic ? 'shown' : 'manual', shown.value)
  }
  function dismiss() {
    // A click or Escape can beat the end of the enter animation.
    opened()
    close()
  }
  function close() {
    if (automatic && !acknowledged) void release(shown.value)
    visible.value = false
    automatic = false
  }

  // A late network result must not cover an import, publication or another window.
  const canPrompt = () => waiting.value && !manualRetry.value && !blocked() && !hidden.value && !visible.value
  watch([canPrompt, claiming], async ([ready, busy]) => {
    if (!ready || busy) return
    claiming.value = true
    const catalogue = items.value
    const unread = available.value.filter(item => item.unread)
    try {
      if (!unread.length) { waiting.value = false; return }
      const { pack_ids } = await knowledgeApi.notices('claim', owner, unread)
      const rows = unread.filter(row => pack_ids.includes(row.pack_id))
      // A retry can replace the catalogue before a previous claim returns.
      if (disposed || !canPrompt() || catalogue !== items.value) await release(rows)
      else {
        waiting.value = false
        // A failed write can outlive its claim. Retry with the fresh claim, without reopening.
        const retry = rows.filter(row => displayed.has(noticeKey(row)))
        if (retry.length) recordDisplay('shown', retry)
        open(rows.filter(row => !displayed.has(noticeKey(row)) && find(row.pack_id)), true)
      }
    } catch {
      if (catalogue === items.value) {
        waiting.value = false
        incomplete.value = true
      }
    } finally { claiming.value = false }
  })

  let timer: number | undefined
  let pollDelay = 1200
  function poll() {
    if (!disposed && timer === undefined && Object.keys(running.value).length) {
      timer = window.setTimeout(reconcile, pollDelay)
    }
  }

  async function reconcile() {
    try {
      const snapshot = Object.entries(running.value)
      const state = await knowledgeApi.updateProgress()
      if (disposed) return
      let settled = false
      let activated = false
      let recover = false
      for (const [key, target] of snapshot) {
        // A concurrent check may already have replaced this target.
        if (running.value[key] !== target) continue
        if (Object.hasOwn(state.running, key)) {
          if (state.running[key] !== target) changedDuringCheck?.add(key)
          running.value[key] = state.running[key]!
          continue
        }
        changedDuringCheck?.add(key)
        const broken = state.broken?.includes(key)
        if (!broken && !Object.hasOwn(state.installed, key)) {
          delete running.value[key]
          settled = true
          continue
        }
        const name = packs().find(p => p.pack_id === key)?.source?.name || key
        if (!broken && state.installed[key] === target) {
          activated = true
          ElMessage.success(name + ' · ' + t('knowledge.updatedPack'))
          items.value = items.value.filter(item => item.pack_id !== key)
          delete failed.value[key]
        } else {
          // A window opened mid-update has no catalogue row for the busy pack.
          if (!broken && !items.value.some(item => item.pack_id === key)) recover = true
          failed.value[key] = Object.hasOwn(state.failures, key) ? state.failures[key]! : 'operation_failed'
          ElMessage.error(name + ' · ' + t(failed.value[key] === 'market_auth_required'
            ? 'knowledge.reasons.market_auth_required' : 'knowledge.updateFailed'))
        }
        delete running.value[key]
        settled = true
      }
      pollDelay = settled ? 1200 : Math.min(8000, pollDelay * 2)
      if (settled) refresh(activated)
      if (recover) await check(true)
    } catch {
      incomplete.value = true
      pollDelay = 8000
    } finally { timer = undefined; poll() }
  }

  function check(retrying = false) {
    if (disposed || !subscribed.value || visible.value) return
    if (checking) return checking
    if (!retrying && Date.now() - lastCheck < 1500) return
    checking = readUpdates(retrying).finally(() => { checking = undefined })
    return checking
  }
  async function readUpdates(retrying: boolean) {
    changedDuringCheck = new Set()
    lastCheck = Date.now()
    try {
      const result = await knowledgeApi.updates()
      if (disposed) return
      // Keep manual entries only for batches we could not check. Never auto-prompt stale rows.
      const retained = result.incomplete ? items.value.filter(row =>
        result.unchecked?.includes(row.pack_id) ?? !result.items.some(item => item.pack_id === row.pack_id)) : []
      items.value = [...result.items, ...retained.map(row => ({ ...row, unread: false }))]
      incomplete.value = result.incomplete
      const confirm: string[] = []
      for (const [key, target] of Object.entries(result.running ?? {})) {
        if (!changedDuringCheck.has(key)) running.value[key] = target
        else if (!running.value[key]) confirm.push(key)
      }
      pollDelay = 1200
      poll()
      if (!retrying && !manualRetry.value) waiting.value = result.items.some(item => item.unread)
      // A settled job and its successor can share a pack ID. Verify against local progress
      // before restarting polling, and keep any changes made during this second read.
      if (confirm.length) {
        changedDuringCheck.clear()
        const state = await knowledgeApi.updateProgress().catch(() => null)
        if (disposed) return
        if (!state) {
          // Other packs can still retry using the catalogue we already fetched.
          incomplete.value = true
          return result
        }
        for (const key of confirm) {
          if (!changedDuringCheck.has(key) && Object.hasOwn(state.running, key)) running.value[key] = state.running[key]!
        }
        poll()
      }
      return result
    } catch { incomplete.value = true }
    finally { changedDuringCheck = undefined }
  }
  async function install() {
    const rows = shown.value.filter(row => selected.value.includes(row.pack_id))
    if (!rows.length || submitted.value) return
    opened()
    submitted.value = true
    try {
      const { queued } = await knowledgeApi.installUpdates(rows)
      if (disposed) return
      for (const row of rows) {
        if (queued.includes(row.pack_id)) {
          changedDuringCheck?.add(row.pack_id)
          running.value[row.pack_id] = row.sha256
          delete failed.value[row.pack_id]
        } else failed.value[row.pack_id] = 'pack_changed'
      }
      if (queued.length !== rows.length) ElMessage.warning(t('knowledge.reasons.market_update_conflict'))
      close()
      pollDelay = 1200
      poll()
      refresh(false)
    } catch { ElMessage.error(t('knowledge.updateFailed')) }
    finally { submitted.value = false }
  }
  onUnmounted(() => {
    disposed = true
    window.clearTimeout(timer)
    close()
    document.removeEventListener('visibilitychange', visibility)
  })
  return reactive({ check, retry, running, failed, manual, find, available, shown, selected, visible, opened, dismiss, install, submitted, incomplete })
}

const UPDATES: InjectionKey<ReturnType<typeof createUpdates>> = Symbol('knowledge updates')
export function provideKnowledgeUpdates(...args: Parameters<typeof createUpdates>) {
  const updates = createUpdates(...args)
  provide(UPDATES, updates)
  return updates
}
export const useKnowledgeUpdates = () => inject(UPDATES, null)
