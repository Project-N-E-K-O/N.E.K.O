<template>
  <div ref="displayTarget" class="hosted-surface-frame" :style="frameStyle">
    <div v-if="display.owned.value" class="plugin-display-exit">
      <el-button data-testid="display-exit" @click="display.exit">{{ t('plugins.display.exit') }}</el-button>
    </div>
    <el-alert
      v-if="runtimeError"
      class="hosted-surface-frame__runtime-alert"
      :type="runtimeErrorFatal ? 'error' : 'warning'"
      show-icon
      :closable="true"
      :title="runtimeErrorTitle"
      :description="runtimeError"
      @close="runtimeError = ''"
    />

    <div v-if="localeChangePending" class="hosted-surface-frame__locale-notice" data-testid="surface-locale-pending">
      {{ t('common.surfaceLanguagePending') }}
      <el-button data-testid="surface-apply-locale" @click="applyDocumentLocale">{{ t('common.surfaceApplyLanguage') }}</el-button>
    </div>

    <!-- Preserve standard alert/confirm/prompt behavior authored by static and service plugins. -->
    <iframe
      v-if="shouldRenderExternalIframe"
      ref="iframeRef"
      :key="`${iframeKey}:${staticSandbox}`"
      :src="surfaceUrl"
      :title="surfaceTitle"
      class="hosted-surface-frame__iframe"
      :sandbox="staticSandbox"
      allow="fullscreen"
      @load="handleLoad"
      @error="handleError"
    />

    <iframe
      v-else-if="(surface.mode === 'hosted-tsx' || surface.mode === 'markdown') && hostedDocument"
      ref="iframeRef"
      :key="iframeKey"
      :srcdoc="hostedDocument"
      :title="surfaceTitle"
      class="hosted-surface-frame__iframe"
      :sandbox="surface.mode === 'hosted-tsx' ? HOSTED_TSX_SANDBOX : HOSTED_MARKDOWN_SANDBOX"
      @load="handleLoad"
      @error="handleError"
    />

    <!-- A replacement load starts at the top instead of inheriting the previous wait's scroll position. -->
    <div v-else :key="currentLoadId" class="hosted-surface-frame__placeholder" :class="{ 'is-unavailable': surface.available === false }" data-testid="surface-placeholder" :data-load-phase="loadPhase">
      <el-icon v-if="loading" :size="42" class="hosted-surface-frame__icon is-loading">
        <SpinnerIcon />
      </el-icon>
      <NekoIcon
        v-else
        :icon="surface.available === false || error ? iconWarningEntry : iconPanelEntry"
        :size="42"
        class="hosted-surface-frame__icon"
        :class="{ 'nk-icon--mono': surface.available === false || error }"
      />
      <h3 aria-live="polite" aria-atomic="true">{{ placeholderTitle }}</h3>
      <p>{{ placeholderText }}</p>
      <p v-if="loading" class="hosted-surface-frame__slow-message" aria-live="polite">
        <span v-if="loadSlow" data-testid="surface-load-slow">{{ t('plugins.ui.loadingSlow') }}</span>
      </p>
      <div v-if="surface.available !== false && surface.mode === 'service' && !isPluginRunning" class="hosted-surface-frame__load-actions">
        <el-button
          type="primary"
          :loading="startingServicePlugin"
          data-testid="surface-start-plugin"
          @click="handleStartServicePlugin"
        >
          {{ t('plugins.start') }}
        </el-button>
      </div>
      <div v-else-if="surface.available !== false && (surface.mode === 'hosted-tsx' || surface.mode === 'markdown')" class="hosted-surface-frame__load-actions">
        <template v-if="error || (loading && loadActionsAvailable)">
          <el-button v-if="!rendererReloadRequired" data-testid="surface-retry" @click="loadHostedTsx">{{ t('market.retry') }}</el-button>
          <el-button data-testid="surface-open-logs" @click="emit('openLogs')">{{ t('plugins.ui.openLogs') }}</el-button>
          <el-button v-if="error" data-testid="surface-reload-page" @click="reloadPage">{{ t('common.languageReload') }}</el-button>
        </template>
      </div>
      <div class="hosted-surface-frame__meta">
        <el-tag class="nk-mono" size="small" effect="plain">{{ surface.kind }}</el-tag>
        <el-tag class="nk-mono" size="small" type="info" effect="plain">{{ surface.mode }}</el-tag>
        <el-tag v-if="surface.entry" class="nk-mono" size="small" type="success" effect="plain">
          {{ surface.entry }}
        </el-tag>
      </div>
    </div>

    <!-- One host-rendered confirmation at a time; sandboxed panels have no allow-modals. -->
    <template v-for="dialog in activeHostedConfirmDialogs" :key="dialog.token">
      <el-dialog
        :model-value="true"
        :title="dialog.title"
        :append-to="hostedConfirmAppendTarget"
        append-to-body
        :close-on-click-modal="false"
        width="min(440px, calc(100vw - 32px))"
        :data-testid="`${dialog.testIdPrefix}-dialog`"
        :before-close="dialog.cancel"
        @update:model-value="(open: boolean) => { if (!open) dialog.cancel() }"
        @close="dialog.cancel"
      >
        <!-- Plugin-supplied text: plain-text interpolation only, never v-html. -->
        <p class="hosted-surface-frame__confirm-message">{{ dialog.message }}</p>
        <ul
          v-if="dialog.fileNames.length"
          class="hosted-surface-frame__confirm-files"
          data-testid="parse-document-confirm-files"
        >
          <li v-for="(name, index) in dialog.fileNames" :key="index">{{ name }}</li>
        </ul>
        <template #footer>
          <el-button text :data-testid="`${dialog.testIdPrefix}-cancel`" @click="dialog.cancel">
            {{ t('common.cancel') }}
          </el-button>
          <el-button type="primary" :data-testid="`${dialog.testIdPrefix}-ok`" @click="dialog.accept">
            {{ t('common.confirm') }}
          </el-button>
        </template>
      </el-dialog>
    </template>
  </div>
</template>

<script setup lang="ts">
import { getActivePinia } from 'pinia'
import { computed, onMounted, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { iconPanelEntry, iconSpinner, iconWarningEntry } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { callPluginHostedSurfaceAction, getPluginHostedSurfaceContext, getPluginHostedSurfaceSource, parseHostedDocument } from '@/api/plugins'
import { loadTsxRenderer, loadMarkdownRenderer } from '@/components/plugin/hosted/rendererModules'
import { HOSTED_MARKDOWN_SANDBOX, HOSTED_TSX_SANDBOX } from '@/components/plugin/hosted/hostedSandbox'
import {
  MAX_HOSTED_DOCUMENT_PARSES_PER_SURFACE,
  PARSE_DOCUMENT_COLLECT_MS,
  acquireHostedDocumentParseSlot,
} from '@/components/plugin/hosted/hostedDocumentParse'
import { NO_DESKTOP_BRIDGE, openExternalUrl, openVerifiedLocalPath, resolvePathWithinRoots } from '@/utils/openExternal'
import { PANEL_FILL_HEIGHT } from '@/utils/constants'
import type { PluginUiSurface } from '@/types/api'
import { OptionalModuleError } from '@/utils/retryableModule'
import { ElMessage, ElMessageBox } from 'element-plus'
import { usePluginDisplayFrame } from '@/composables/usePluginDisplay'
import { displayRevision } from '@/composables/usePluginDisplayDialog'
import { usePluginStartGate } from '@/composables/usePluginStartGate'
import { showActionError } from '@/composables/usePluginStopAction'
import { usePluginStore } from '@/stores/plugin'
const SpinnerIcon = nekoElIcon(iconSpinner)

const props = withDefaults(defineProps<{
  pluginId: string
  surface: PluginUiSurface
  height?: string
  active?: boolean
  activationRevision?: number
}>(), {
  height: PANEL_FILL_HEIGHT,
  active: false,
  activationRevision: 0,
})

const emit = defineEmits<{
  load: []
  error: [error: string]
  openLogs: []
  message: [data: unknown]
}>()

const { locale, t } = useI18n()
const pluginStore = getActivePinia() ? usePluginStore() : null
const startGate = getActivePinia() ? usePluginStartGate() : null
const startingServicePlugin = ref(false)
const isExternalIframeMode = computed(() => props.surface.mode === 'static' || props.surface.mode === 'service')
const isPluginRunning = computed(() => pluginStore?.getPluginById(props.pluginId)?.status === 'running')
const staticSandbox = computed(() => {
  const flags = 'allow-scripts allow-forms allow-popups allow-same-origin allow-modals'
  return props.surface.kind === 'panel' && props.surface.permissions?.includes('file:download')
    ? flags + ' allow-downloads'
    : flags
})
const staticDocumentSandbox = computed(() => isExternalIframeMode.value ? staticSandbox.value : null)
const iframeRef = ref<HTMLIFrameElement | null>(null)
const displayTarget = ref<HTMLElement | null>(null)
const display = usePluginDisplayFrame({
  target: displayTarget,
  active: () => (
    props.active
    && props.surface.kind === 'panel'
    && props.surface.available !== false
    && (props.surface.mode !== 'service' || isPluginRunning.value)
  ),
  identity: () => `${props.pluginId}:${props.surface.kind}:${props.surface.id}:${props.surface.mode}:${props.surface.entry}:${props.surface.url}`,
  name: () => props.pluginId,
  connect: (connectionId) => {
    const origin = trustedIframeOrigin.value === 'null' ? '*' : trustedIframeOrigin.value
    iframeRef.value?.contentWindow?.postMessage({ type: 'neko-plugin-display-connect', connectionId }, origin)
  },
  notify: (state, documentId, connectionId) => {
    const origin = trustedIframeOrigin.value === 'null' ? '*' : trustedIframeOrigin.value
    iframeRef.value?.contentWindow?.postMessage({ type: 'neko-plugin-display-state', documentId, connectionId, state }, origin)
  },
})
const iframeKey = ref(0)
const staticSurfaceReady = ref(false)
const pendingStaticSurfaceMessages: unknown[] = []
const maxPendingStaticSurfaceMessages = 100
const hostedDocument = ref('')
const loading = ref(false)
type HostedLoadPhase = 'idle' | 'resources' | 'context' | 'render'
const loadPhase = ref<HostedLoadPhase>('idle')
const loadSlow = ref(false)
const loadActionsAvailable = ref(false)
const HOSTED_LOAD_SLOW_MS = 3000
let loadSlowTimer: number | null = null
const error = ref('')
const rendererReloadRequired = ref(false)
// A live plugin document owns its language. An app-language update must not
// discard drafts or cancel a surviving static document's pending mutations.
const documentLocale = ref<string | null>(null)
const localeChangePending = computed(() => !!hostedDocument.value && props.surface.mode !== 'markdown'
  && documentLocale.value !== String(locale.value))
const runtimeError = ref('')
const runtimeErrorFatal = ref(false)
let currentLoadId = 0
let sourceController: AbortController | null = null
let hostedRequestGeneration = 0
let componentMounted = false
// Host-rendered confirmation shared by document parsing and panel actions.
// 'host_cancel' means the host dropped it (cancel message, surface switch,
// unmount) and nobody is waiting for an answer; 'timeout' means its deadline
// passed while still open.
type HostedConfirmOutcome = 'confirm' | 'user_cancel' | 'host_cancel' | 'timeout'
type HostedConfirmEntry = {
  requestId: string
  // parseDocument only: the file name shown in the dialog.
  fileName: string
  resolve: (outcome: HostedConfirmOutcome) => void
}
// An action confirmation has one entry. A parseDocument confirmation collects
// the calls that arrive within PARSE_DOCUMENT_COLLECT_MS of the first one (one
// call per file from the same user action) and is shown only after that, so
// the list on screen is exactly what "confirm" allows. Later calls never join
// a confirmation that is already shown. The object is replaced on every change
// so the shallowRef re-renders the dialog.
type PendingHostedConfirm = {
  token: number
  title: string
  // Action confirmations only; a parseDocument message is built from entries.
  message: string
  pluginId: string
  testIdPrefix: string
  kind: 'parseDocument' | 'action'
  entries: HostedConfirmEntry[]
  collecting: boolean
  accept: () => void
  cancel: () => void
  dispose: () => void
}
let hostedConfirmToken = 0
const pendingHostedConfirm = shallowRef<PendingHostedConfirm | null>(null)
const activeHostedConfirmDialogs = computed(() => {
  const pending = pendingHostedConfirm.value
  if (!pending || pending.collecting || !pending.entries.length) return []
  let message = pending.message
  let fileNames: string[] = []
  if (pending.kind === 'parseDocument') {
    if (pending.entries.length === 1) {
      message = t('plugins.ui.parseDocumentConfirm', { plugin: pending.pluginId, file: pending.entries[0].fileName })
    } else {
      message = t('plugins.ui.parseDocumentConfirmBatch', { plugin: pending.pluginId, count: pending.entries.length })
      fileNames = pending.entries.map((entry) => entry.fileName)
    }
  }
  return [{
    token: pending.token,
    title: pending.title,
    message,
    fileNames,
    testIdPrefix: pending.testIdPrefix,
    accept: pending.accept,
    cancel: pending.cancel,
  }]
})
// Directories this plugin's panel may open, taken only from the host's own
// context reads. Never from the panel's messages.
let openPathRoots: string[] | null = null
const fullscreenRevision = ref(0)
function handleFullscreenChange() {
  fullscreenRevision.value += 1
}
// Overlays must live inside the fullscreen element to stay visible.
function fullscreenOverlayTarget(): HTMLElement | null {
  const target = displayTarget.value
  if (typeof document !== 'undefined' && target && document.fullscreenElement === target) return target
  return null
}
const hostedConfirmAppendTarget = computed<string | HTMLElement>(() => {
  void displayRevision.value
  void fullscreenRevision.value
  void pendingHostedConfirm.value
  return fullscreenOverlayTarget() ?? 'body'
})
type HostMessageEntry = { target: HTMLElement; handle: { close: () => void } | undefined }
const openHostMessages = new Map<string, HostMessageEntry>()
function showHostMessage(type: 'warning' | 'error', message: string) {
  // Element Plus grouping is not used: a grouped message is reused in place
  // and would stay on its old mount target after entering or leaving
  // fullscreen. Instead, a repeat of a message that is still visible on the
  // same target is dropped, and one on another target is replaced.
  const target = fullscreenOverlayTarget() ?? document.body
  const key = `${type}\u0000${message}`
  const existing = openHostMessages.get(key)
  if (existing && existing.target === target) return
  existing?.handle?.close()
  const entry: HostMessageEntry = { target, handle: undefined }
  openHostMessages.set(key, entry)
  entry.handle = ElMessage({
    type,
    message,
    appendTo: target,
    onClose: () => {
      if (openHostMessages.get(key) === entry) openHostMessages.delete(key)
    },
  })
}
const hostedDocumentControllers = new Map<string, AbortController>()
// parseDocument requests of this surface from the confirmation until the
// response: they count toward MAX_HOSTED_DOCUMENT_PARSES_PER_SURFACE.
const activeHostedDocumentRequests = new Set<string>()
const hostedActionControllers = new Map<string, AbortController>()
const contextControllers = new Set<AbortController>()
let contextQueue: Promise<unknown> = Promise.resolve()

function settlePendingHostedConfirm(
  outcome: HostedConfirmOutcome,
  filter?: { token?: number; requestId?: string },
) {
  const current = pendingHostedConfirm.value
  if (!current) return
  if (filter?.token !== undefined && current.token !== filter.token) return
  let settled = current.entries
  let remaining: HostedConfirmEntry[] = []
  if (filter?.requestId !== undefined) {
    // Only that request leaves; the rest of a parseDocument batch stays open.
    settled = current.entries.filter((entry) => entry.requestId === filter.requestId)
    if (!settled.length) return
    remaining = current.entries.filter((entry) => entry.requestId !== filter.requestId)
  }
  if (remaining.length) {
    pendingHostedConfirm.value = { ...current, entries: remaining }
  } else {
    pendingHostedConfirm.value = null
    current.dispose()
  }
  for (const entry of settled) entry.resolve(outcome)
}

function releasePendingHostedConfirm(requestIdToCancel?: string) {
  settlePendingHostedConfirm(
    'host_cancel',
    requestIdToCancel !== undefined ? { requestId: requestIdToCancel } : undefined,
  )
}

// Callers must check pendingHostedConfirm first: confirmations are serialized.
function openHostedConfirm(options: {
  requestId: string
  title: string
  message: string
  testIdPrefix: string
  kind: 'parseDocument' | 'action'
  // parseDocument only.
  fileName?: string
  // When set, the dialog closes itself with 'timeout' at this time.
  deadline?: number
}): Promise<HostedConfirmOutcome> {
  const token = ++hostedConfirmToken
  return new Promise<HostedConfirmOutcome>((resolve) => {
    const deadline = options.deadline
    const timer = deadline === undefined
      ? undefined
      : window.setTimeout(() => settlePendingHostedConfirm('timeout', { token }), Math.max(0, deadline - Date.now()))
    const collectTimer = options.kind === 'parseDocument'
      ? window.setTimeout(() => {
        const current = pendingHostedConfirm.value
        if (current?.token === token) pendingHostedConfirm.value = { ...current, collecting: false }
      }, PARSE_DOCUMENT_COLLECT_MS)
      : undefined
    pendingHostedConfirm.value = {
      token,
      title: options.title,
      message: options.message,
      pluginId: props.pluginId,
      testIdPrefix: options.testIdPrefix,
      kind: options.kind,
      entries: [{ requestId: options.requestId, fileName: options.fileName ?? '', resolve }],
      collecting: collectTimer !== undefined,
      accept: () => {
        // The dialog is not rendered while collecting; refuse a stray accept.
        if (pendingHostedConfirm.value?.collecting) return
        settlePendingHostedConfirm('confirm', { token })
      },
      cancel: () => settlePendingHostedConfirm('user_cancel', { token }),
      dispose: () => {
        if (timer !== undefined) window.clearTimeout(timer)
        if (collectTimer !== undefined) window.clearTimeout(collectTimer)
      },
    }
  })
}

// Adds a parseDocument call to the confirmation that is still collecting
// calls from the same user action. Callers check that it is collecting.
function joinParseDocumentConfirm(requestId: string, fileName: string): Promise<HostedConfirmOutcome> {
  return new Promise<HostedConfirmOutcome>((resolve) => {
    const current = pendingHostedConfirm.value!
    pendingHostedConfirm.value = { ...current, entries: [...current.entries, { requestId, fileName, resolve }] }
  })
}

// Split host-only fields off a context read. `paths` holds absolute local
// directories (they include the OS user name); the host keeps them for the
// open-path check and never forwards them into the panel iframe.
function splitHostOnlyContext<T>(context: T): { context: T; roots: string[] } {
  if (!context || typeof context !== 'object' || Array.isArray(context)) return { context, roots: [] }
  const { paths, ...panelContext } = context as Record<string, unknown>
  const record = paths && typeof paths === 'object' ? paths as Record<string, unknown> : {}
  const roots = [record.plugin_dir, record.plugin_dir_unresolved, record.data_dir]
    .filter((value): value is string => typeof value === 'string' && !!value.trim())
  return { context: panelContext as T, roots }
}

function readContextInOrder() {
  const generation = hostedRequestGeneration
  const pluginId = props.pluginId
  const params = { kind: props.surface.kind, id: props.surface.id, locale: documentLocale.value ?? String(locale.value) }
  const task = contextQueue.then(async () => {
    if (!componentMounted || generation !== hostedRequestGeneration) throw new Error('Surface changed')
    const controller = new AbortController()
    contextControllers.add(controller)
    try {
      const split = splitHostOnlyContext(await getPluginHostedSurfaceContext(pluginId, params, { signal: controller.signal, suppressErrorMessage: true }))
      if (componentMounted && generation === hostedRequestGeneration) openPathRoots = split.roots
      return split.context
    } finally { contextControllers.delete(controller) }
  })
  contextQueue = task.catch(() => {})
  return task
}

function abortAllHostedRequests(reason: string) {
  releasePendingHostedConfirm()
  openPathRoots = null
  for (const controller of contextControllers) controller.abort(reason)
  contextControllers.clear()
  contextQueue = Promise.resolve()
  for (const controller of hostedDocumentControllers.values()) controller.abort(reason)
  hostedDocumentControllers.clear()
  for (const controller of hostedActionControllers.values()) controller.abort(reason)
  hostedActionControllers.clear()
}

const HOST_STARTUP_RETRY_DELAYS_MS = [100, 200, 400, 800, 1600] as const
const MAX_HOSTED_DOCUMENT_BYTES = 16 * 1024 * 1024
const DEFAULT_HOSTED_CONFIRM_MS = 120000
const MAX_HOSTED_CONFIRM_MS = 10 * 60 * 1000
// Must stay in sync with the margin the panel runtime adds to its confirm request.
const HOSTED_CONFIRM_RESPONSE_MARGIN_MS = 5000
const MAX_HOSTED_CONFIRM_MESSAGE_CHARS = 2000
const HOSTED_DOCUMENT_MIME_BY_EXTENSION = {
  pdf: 'application/pdf',
  docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
} as const

type HostedBridgeError = {
  message: string
  code?: string
  details?: unknown
  status?: number
}

const frameStyle = computed(() => ({
  height: props.height,
}))

const surfaceTitle = computed(() => {
  return props.surface.title || props.surface.id || props.pluginId
})

const surfaceUrl = computed(() => {
  const explicitUrl = props.surface.url || props.surface.ui_path
  if (explicitUrl) return explicitUrl
  if (props.surface.mode === 'static') {
    // LEGACY_STATIC_UI_COMPAT:
    // Static surfaces currently use the old /plugin/{id}/ui/ route.
    // Later this URL should come from the unified surface metadata.
    return `/plugin/${encodeURIComponent(props.pluginId)}/ui/`
  }
  if (props.surface.mode === 'service') {
    return `/plugin/${encodeURIComponent(props.pluginId)}/service/`
  }
  return ''
})

const shouldRenderExternalIframe = computed(() => (
  props.surface.available !== false && Boolean(surfaceUrl.value)
  && (props.surface.mode === 'static' || (props.surface.mode === 'service' && isPluginRunning.value))
))

// PR #1480 review-fix 1.30: trust boundary for postMessage between this
// component and the embedded iframe. Two iframe modes coexist:
//
//   - ``surface.mode === 'static'`` / ``'service'``: iframe loads ``surfaceUrl`` (an http(s)
//     URL or a same-origin path). Legacy static plugins rely on same-origin
//     `/runs`, `/security/csrf-token`, `/plugin/{id}/ui-api/*`, ES modules,
//     and `localStorage`, so keep same-origin until static plugins move to a
//     dedicated origin (tracked separately). The trusted origin is parsed from
//     that URL and resolved against ``window.location.origin`` for relative paths.
//
//   - ``hosted-tsx`` / ``markdown``: iframe is loaded via ``srcdoc=...``. The
//     spec mandates these iframes report ``event.origin === 'null'`` (an opaque
//     origin), so we accept the literal string ``'null'`` as the trusted
//     origin sentinel for srcdoc iframes.
const trustedIframeOrigin = computed(() => {
  if (isExternalIframeMode.value) {
    const url = surfaceUrl.value
    if (!url) return window.location.origin
    try {
      return new URL(url, window.location.origin).origin
    } catch {
      return window.location.origin
    }
  }
  // srcdoc iframes (hosted-tsx / markdown). Per HTML spec the resulting origin
  // is opaque and is reported as the literal string 'null'.
  return 'null'
})

const loadPhaseTitle = computed(() => {
  if (loadPhase.value === 'resources') return t('plugins.ui.loadingResources')
  if (loadPhase.value === 'context') return t('plugins.ui.loadingContext')
  if (loadPhase.value === 'render') return t('plugins.ui.loadingRender')
  return t('plugins.ui.loading')
})

const placeholderTitle = computed(() => {
  if (loading.value) return loadPhaseTitle.value
  if (error.value) return t('plugins.ui.loadError')
  if (props.surface.available === false) return t('plugins.ui.surfaceUnavailable')
  if (props.surface.mode === 'service' && !isPluginRunning.value) return t('plugins.ui.serviceNotRunningTitle')
  if (props.surface.mode === 'hosted-tsx') return t('plugins.ui.hostedTsxPending')
  if (props.surface.mode === 'markdown') return t('plugins.ui.markdownPending')
  if (props.surface.mode === 'auto') return t('plugins.ui.autoPending')
  return t('plugins.ui.surfaceUnavailable')
})

const placeholderText = computed(() => {
  if (error.value) {
    return loadPhase.value === 'idle' ? error.value : t('plugins.ui.loadStageError', {
      stage: loadPhaseTitle.value,
      message: error.value,
    })
  }
  if (loading.value) {
    if (loadPhase.value === 'context') return t('plugins.ui.loadingContextHint')
    if (loadPhase.value === 'render') return t('plugins.ui.loadingRenderHint')
    return t('plugins.ui.loadingResourcesHint')
  }
  if (props.surface.available === false) return t('plugins.ui.surfaceEntryMissing')
  if (props.surface.mode === 'service' && !isPluginRunning.value) return t('plugins.ui.serviceNotRunningDescription')
  if (props.surface.mode === 'static') return t('plugins.ui.noUI')
  return t('plugins.ui.hostedRuntimePending')
})

const runtimeErrorTitle = computed(() => {
  return runtimeErrorFatal.value ? t('plugins.ui.loadError') : t('plugins.ui.controlError')
})

function readResponseHeader(headers: Record<string, any> | undefined, name: string) {
  if (!headers || typeof headers !== 'object') return ''
  if (typeof headers.get === 'function') {
    const got = headers.get(name)
    if (got !== undefined && got !== null) return String(got)
  }
  const value = headers[name] ?? headers[name.toLowerCase()]
  if (Array.isArray(value)) return value.length > 0 ? String(value[0] || '') : ''
  return typeof value === 'string' ? value : ''
}

function normalizeHostedBridgeError(caught: any): HostedBridgeError {
  const data = caught?.response?.data
  const detail = data?.detail
  const status = typeof caught?.response?.status === 'number' ? caught.response.status : undefined
  let code = readResponseHeader(caught?.response?.headers, 'X-Error-Code')
  let details: unknown
  let message = ''

  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const record = detail as Record<string, any>
    if (!code && typeof record.code === 'string') code = record.code
    if (record.details !== undefined) details = record.details
    if (typeof record.message === 'string') message = record.message
    else if (typeof record.detail === 'string') message = record.detail
  } else if (typeof detail === 'string') {
    message = detail
  }

  if (!code && typeof data?.code === 'string') code = data.code
  if (details === undefined && data?.details !== undefined) details = data.details
  if (code === 'PLUGIN_NOT_RUNNING') {
    const localized = t('plugins.hostedUi.pluginNotRunning')
    if (localized && localized !== 'plugins.hostedUi.pluginNotRunning') message = localized
  }
  if (!message && typeof data?.message === 'string') message = data.message
  if (!message) message = caught?.message || String(caught)

  return { message, code: code || undefined, details, status }
}

function handleLoad() {
  display.connectDocument()
  if (isExternalIframeMode.value) {
    staticSurfaceReady.value = true
    flushStaticSurfaceMessages()
  }
  postActivation()
  emit('load')
}

async function handleStartServicePlugin() {
  if (!startGate || startingServicePlugin.value) return
  startingServicePlugin.value = true
  try {
    await startGate.startWithReview(props.pluginId)
  } catch (caught: any) {
    showActionError(caught, t('messages.startFailed'))
  } finally {
    startingServicePlugin.value = false
  }
}

function postActivation() {
  if (!props.active || !Number.isSafeInteger(props.activationRevision) || props.activationRevision < 0) return
  const targetOrigin = trustedIframeOrigin.value === 'null' ? '*' : trustedIframeOrigin.value
  iframeRef.value?.contentWindow?.postMessage({
    type: 'neko-hosted-surface-activated',
    payload: {
      surfaceId: props.surface.id,
      revision: props.activationRevision,
    },
  }, targetOrigin)
}

function handleError() {
  loading.value = false
  staticSurfaceReady.value = false
  error.value = t('plugins.ui.loadError')
  emit('error', t('plugins.ui.loadError'))
}

function flushStaticSurfaceMessages() {
  const target = iframeRef.value?.contentWindow
  if (!target || !staticSurfaceReady.value) return
  const targetOrigin = trustedIframeOrigin.value === 'null' ? '*' : trustedIframeOrigin.value
  for (const message of pendingStaticSurfaceMessages.splice(0)) {
    target.postMessage(message, targetOrigin)
  }
}

function sendSurfaceMessage(message: unknown) {
  if (!isExternalIframeMode.value) return
  const target = iframeRef.value?.contentWindow
  if (target && staticSurfaceReady.value) {
    const targetOrigin = trustedIframeOrigin.value === 'null' ? '*' : trustedIframeOrigin.value
    target.postMessage(message, targetOrigin)
    return
  }
  if (pendingStaticSurfaceMessages.length >= maxPendingStaticSurfaceMessages) {
    pendingStaticSurfaceMessages.shift()
  }
  pendingStaticSurfaceMessages.push(message)
}

// Some browsers cache module evaluation failures until document reload. Do not
// auto-reload (it would destroy user work); expose an explicit escape hatch.
function reloadPage() { window.location.reload() }

function clearLoadDelay(resetActions = true) {
  if (loadSlowTimer !== null) window.clearTimeout(loadSlowTimer)
  loadSlowTimer = null
  loadSlow.value = false
  if (resetActions) loadActionsAvailable.value = false
}

function enterLoadPhase(phase: Exclude<HostedLoadPhase, 'idle'>, loadId: number) {
  // Stage timing resets, but an escape hatch already offered by this load
  // stays available without removing the user's focused button.
  clearLoadDelay(false)
  loadPhase.value = phase
  // Document construction is synchronous; only its error attribution is
  // observable, so it needs no slow-loading timer.
  if (phase === 'render') return
  // One timer per phase, owned by this load. Retry/teardown must not let an
  // older read mark a replacement surface as slow.
  loadSlowTimer = window.setTimeout(() => {
    if (!componentMounted || loadId !== currentLoadId || loadPhase.value !== phase || !loading.value) return
    loadSlowTimer = null
    loadSlow.value = true
    loadActionsAvailable.value = true
  }, HOSTED_LOAD_SLOW_MS)
}

function invalidateSurfaceLoad() {
  display.invalidateDocument()
  clearLoadDelay()
  loadPhase.value = 'idle'
  sourceController?.abort('surface-replaced')
  sourceController = null
  currentLoadId += 1
  hostedRequestGeneration += 1
  abortAllHostedRequests('surface-changed')
  hostedDocument.value = ''
}

async function loadHostedTsx() {
  // Invalidate even for static/unavailable transitions: an earlier source or
  // chunk may still resolve. Never let it publish into the replacement frame.
  invalidateSurfaceLoad()
  const loadId = currentLoadId
  const pluginId = props.pluginId
  const surface = { ...props.surface }
  const requestLocale = String(locale.value)
  const title = surfaceTitle.value
  rendererReloadRequired.value = false
  const isCurrent = () => componentMounted && loadId === currentLoadId
  error.value = ''
  runtimeError.value = ''
  runtimeErrorFatal.value = false
  loading.value = false
  if (!componentMounted || !['hosted-tsx', 'markdown'].includes(surface.mode) || surface.available === false) return
  loading.value = true
  enterLoadPhase('resources', loadId)
  const controller = new AbortController()
  sourceController = controller
  const requestConfig = { signal: controller.signal, suppressErrorMessage: true }
  try {
    // Observe import failure immediately; don't leave a rejected import promise
    // unhandled while source/context is pending. Compilation remains synchronous
    // inside the selected module, not secretly described as worker-based.
    const renderer = surface.mode === 'markdown' ? loadMarkdownRenderer() : loadTsxRenderer()
    const [response, module] = await Promise.all([
      getPluginHostedSurfaceSource(pluginId, { kind: surface.kind, id: surface.id, locale: requestLocale }, requestConfig),
      renderer,
    ])
    if (!isCurrent()) return
    let document: string
    if (surface.mode === 'markdown') {
      enterLoadPhase('render', loadId)
      document = (module as Awaited<ReturnType<typeof loadMarkdownRenderer>>).buildMarkdownDocument(response.source, title, requestLocale)
    } else {
      enterLoadPhase('context', loadId)
      const split = splitHostOnlyContext(await getPluginHostedSurfaceContext(pluginId, { kind: surface.kind, id: surface.id, locale: requestLocale }, requestConfig))
      if (!isCurrent()) return
      openPathRoots = split.roots
      const context = split.context
      enterLoadPhase('render', loadId)
      document = (module as Awaited<ReturnType<typeof loadTsxRenderer>>).buildHostedTsxDocument({
        source: response.source,
        sourcePath: response.source_path,
        dependencies: response.dependencies,
        pluginId,
        surface,
        context,
        locale: requestLocale,
        errorLabels: {
          renderFailed: t('plugins.hostedUi.renderFailed'),
          rerender: t('plugins.hostedUi.rerender'),
          copyError: t('plugins.hostedUi.copyError'),
          openLogs: t('plugins.hostedUi.openLogs'),
        },
      })
    }
    if (!isCurrent()) return
    documentLocale.value = requestLocale
    hostedDocument.value = document
    iframeKey.value += 1
  } catch (caught: any) {
    if (!isCurrent()) return
    error.value = normalizeHostedBridgeError(caught).message
    rendererReloadRequired.value = caught instanceof OptionalModuleError && caught.reloadRequired
    emit('error', error.value)
  } finally {
    controller.abort('surface-load-finished')
    if (sourceController === controller) sourceController = null
    if (isCurrent()) {
      clearLoadDelay()
      loading.value = false
      // Keep the failed phase for error attribution. Construction is still
      // synchronous; this state does not claim to track compile progress.
      if (!error.value) loadPhase.value = 'idle'
    }
  }
}

function handleMessage(event: MessageEvent) {
  // PR #1480 review-fix 1.30: enforce the trust boundary on inbound messages.
  // Both checks are required:
  //   - ``event.source`` ensures the message comes from THIS iframe (not from
  //     some other iframe that happens to share an origin).
  //   - ``event.origin`` ensures the iframe has not been redirected to a
  //     third-party origin since it was loaded; without this, a malicious
  //     navigation inside the iframe could let attacker code act as the
  //     plugin.
  if (event.source !== iframeRef.value?.contentWindow) return
  if (event.origin !== trustedIframeOrigin.value) return
  const data = event.data
  if (data && typeof data === 'object' && display.handleMessage(data, message => {
    iframeRef.value?.contentWindow?.postMessage(message, trustedIframeOrigin.value === 'null' ? '*' : trustedIframeOrigin.value)
  })) return
  if (data && typeof data === 'object' && data.type === 'neko-hosted-surface-error') {
    const message = typeof data.payload?.message === 'string' ? data.payload.message : t('plugins.ui.loadError')
    // The same failure in the panel's language; the log keeps the stable `message`.
    const shown = typeof data.payload?.displayMessage === 'string' ? data.payload.displayMessage : message
    const fatal = data.payload?.fatal !== false
    runtimeError.value = shown
    runtimeErrorFatal.value = fatal
    console.error('[HostedSurfaceFrame] plugin UI error', {
      pluginId: props.pluginId,
      surface: `${props.surface.kind}:${props.surface.id}`,
      fatal,
      scope: data.payload?.scope,
      details: data.payload?.details,
      message,
    })
    if (fatal) error.value = shown
    emit('error', message)
    return
  }
  if (data && typeof data === 'object' && data.type === 'neko-hosted-surface-console') {
    const level = typeof data.payload?.level === 'string' ? data.payload.level : 'log'
    const args = Array.isArray(data.payload?.args) ? data.payload.args : []
    const consoleMethod: 'debug' | 'info' | 'warn' | 'error' | 'log' = level === 'debug' || level === 'info' || level === 'warn' || level === 'error' ? level : 'log'
    console[consoleMethod]('[HostedSurfaceFrame] plugin UI console', {
      pluginId: props.pluginId,
      surface: `${props.surface.kind}:${props.surface.id}`,
      args,
      timestamp: data.payload?.timestamp,
    })
    emit('message', data)
    return
  }
  if (data && typeof data === 'object' && data.type === 'neko-hosted-surface-open-logs') {
    emit('openLogs')
    return
  }
  if (data && typeof data === 'object' && data.type === 'neko-hosted-surface-open-external') {
    const url = typeof data.payload?.url === 'string' ? data.payload.url : ''
    if (url) openExternalUrl(url)
    return
  }
  if (data && typeof data === 'object' && data.type === 'neko-hosted-surface-open-path') {
    const path = typeof data.payload?.path === 'string' ? data.payload.path : ''
    if (path) void openHostedSurfacePath(path)
    return
  }
  if (data && typeof data === 'object' && data.type === 'neko-hosted-surface-cancel') {
    const requestId = typeof data.requestId === 'string' ? data.requestId : ''
    if (requestId) {
      releasePendingHostedConfirm(requestId)
    }
    hostedDocumentControllers.get(requestId)?.abort('client-cancelled')
    hostedActionControllers.get(requestId)?.abort('client-cancelled')
    return
  }
  if (data && typeof data === 'object' && data.type === 'neko-hosted-surface-request') {
    handleHostedRequest(data)
    return
  }
  if (data && typeof data === 'object' && typeof data.type === 'string') {
    emit('message', data)
  }
}

// Scope: the plugin's own plugin directory and data directory (and anything
// below them), compared by whole path segments after lexical normalization.
async function openHostedSurfacePath(rawPath: string) {
  const generation = hostedRequestGeneration
  let roots = openPathRoots
  if (roots === null) {
    // Markdown surfaces never load context, so read it on first use.
    try {
      await readContextInOrder()
    } catch (caught: unknown) {
      if (!componentMounted || generation !== hostedRequestGeneration) return
      showHostMessage('error', t('plugins.ui.openPathFailed', { message: caught instanceof Error ? caught.message : String(caught) }))
      return
    }
    if (!componentMounted || generation !== hostedRequestGeneration) return
    // readContextInOrder stored the roots for this generation.
    roots = openPathRoots ?? []
  }
  const target = resolvePathWithinRoots(rawPath, roots)
  if (!target) {
    showHostMessage('warning', t('plugins.ui.openPathOutOfScope'))
    return
  }
  try {
    await openVerifiedLocalPath(target)
  } catch (caught: unknown) {
    if ((caught as { code?: unknown } | null)?.code === NO_DESKTOP_BRIDGE) {
      showHostMessage('warning', t('plugins.ui.openPathNoBridge'))
      return
    }
    showHostMessage('error', t('plugins.ui.openPathFailed', { message: caught instanceof Error ? caught.message : String(caught) }))
  }
}

async function handleHostedRequest(data: any) {
  const requestId = typeof data.requestId === 'string' ? data.requestId : ''
  const method = typeof data.method === 'string' ? data.method : ''
  const actionId = method === 'call' ? String(data.payload?.actionId || '') : ''
  const userInitiated = (method === 'call' || method === 'parseDocument' || method === 'confirm') && data.userInitiated === true
  const requestGeneration = hostedRequestGeneration
  let responded = false
  const isCurrentRequest = () => componentMounted && requestGeneration === hostedRequestGeneration
  const respond = (payload: Record<string, any>) => {
    if (responded || !isCurrentRequest()) return
    responded = true
    // PR #1480 review-fix 1.30: target the trusted origin instead of '*'.
    // For srcdoc iframes (opaque origin, reported as 'null'), the postMessage
    // spec rejects 'null' as a target; the standard idiom is to use '*' and
    // rely on the source/origin checks in handleMessage to enforce trust.
    const targetOrigin = trustedIframeOrigin.value === 'null' ? '*' : trustedIframeOrigin.value
    iframeRef.value?.contentWindow?.postMessage({
      type: 'neko-hosted-surface-response',
      requestId,
      ...payload,
    }, targetOrigin)
  }
  if (!requestId) return
  try {
    if (method === 'call') {
      const args = data.payload?.args && typeof data.payload.args === 'object' ? data.payload.args : {}
      const timeoutMs = Number(data.timeoutMs)
      const hasRequestDeadline = Number.isFinite(timeoutMs) && timeoutMs > 0
      const requestDeadline = hasRequestDeadline ? Date.now() + timeoutMs : undefined
      const pluginId = props.pluginId
      const surfaceKind = props.surface.kind
      const surfaceId = props.surface.id
      const requestLocale = documentLocale.value ?? String(locale.value)
      const controller = new AbortController()
      hostedActionControllers.set(requestId, controller)
      try {
        for (let attempt = 0; ; attempt += 1) {
          try {
            const remainingTimeoutMs = requestDeadline === undefined
              ? undefined
              : Math.max(1, Math.ceil(requestDeadline - Date.now()))
            const result = await callPluginHostedSurfaceAction(pluginId, actionId, args, {
              kind: surfaceKind,
              id: surfaceId,
              locale: requestLocale,
              timeoutMs: remainingTimeoutMs,
              signal: controller.signal,
              userInitiated,
            })
            if (controller.signal.aborted) return
            respond({ ok: true, result })
            return
          } catch (caught: any) {
            if (controller.signal.aborted) return
            const bridgeError = normalizeHostedBridgeError(caught)
            const retryDelayMs = HOST_STARTUP_RETRY_DELAYS_MS[attempt]
            if (userInitiated || bridgeError.code !== 'PLUGIN_NOT_RUNNING' || retryDelayMs === undefined) {
              throw caught
            }
            if (!isCurrentRequest()) return
            if (requestDeadline !== undefined && retryDelayMs >= requestDeadline - Date.now()) {
              throw caught
            }
            await new Promise<void>((resolve) => window.setTimeout(resolve, retryDelayMs))
            if (controller.signal.aborted || !isCurrentRequest()) return
          }
        }
      } finally {
        if (hostedActionControllers.get(requestId) === controller) {
          hostedActionControllers.delete(requestId)
        }
      }
    }
    if (method === 'refresh') {
      const context = await readContextInOrder()
      respond({ ok: true, result: context })
      return
    }
    if (method === 'parseDocument') {
      if (!props.surface.permissions?.includes('document:parse')) {
        respond({
          ok: false,
          error: 'This hosted surface is not allowed to parse documents.',
          code: 'document_parse_permission_denied',
        })
        return
      }
      if (!userInitiated) {
        respond({
          ok: false,
          error: 'Document parsing must be started by a user action.',
          code: 'document_parse_permission_denied',
        })
        return
      }
      const file = data.payload?.file
      if (typeof File === 'undefined' || !(file instanceof File)) {
        respond({ ok: false, error: 'parseDocument requires one File.', code: 'unsupported_document' })
        return
      }
      if (file.size > MAX_HOSTED_DOCUMENT_BYTES) {
        respond({ ok: false, error: 'Document exceeds the 16 MiB upload limit.', code: 'document_too_large' })
        return
      }
      const extension = file.name.split('.').pop()?.toLowerCase() || ''
      const expectedMime = HOSTED_DOCUMENT_MIME_BY_EXTENSION[extension as keyof typeof HOSTED_DOCUMENT_MIME_BY_EXTENSION]
      if (!expectedMime || (file.type && ![expectedMime, 'application/octet-stream'].includes(file.type))) {
        respond({ ok: false, error: 'Only PDF and DOCX documents are supported.', code: 'unsupported_document' })
        return
      }
      const pendingConfirm = pendingHostedConfirm.value
      if (pendingConfirm?.kind === 'action') {
        respond({
          ok: false,
          // Code kept for existing parseDocument callers; only the text says why.
          error: 'Another confirmation is already pending.',
          code: 'document_parse_permission_denied',
        })
        return
      }
      if (pendingConfirm && !pendingConfirm.collecting) {
        // The user is already looking at a list; this call must not ride on
        // that answer. The plugin can ask again from a new user action.
        respond({
          ok: false,
          error: 'A document parsing confirmation is already open.',
          code: 'document_parse_busy',
        })
        return
      }
      if (activeHostedDocumentRequests.has(requestId)) {
        respond({
          ok: false,
          error: 'A document parsing request with this requestId is already in progress.',
          code: 'document_parse_busy',
        })
        return
      }
      if (activeHostedDocumentRequests.size >= MAX_HOSTED_DOCUMENT_PARSES_PER_SURFACE) {
        respond({
          ok: false,
          error: `At most ${MAX_HOSTED_DOCUMENT_PARSES_PER_SURFACE} documents can be waiting or parsing at once.`,
          code: 'document_parse_busy',
        })
        return
      }
      activeHostedDocumentRequests.add(requestId)
      try {
        const requestedTimeoutMs = Number(data.timeoutMs)
        const timeoutMs = Number.isFinite(requestedTimeoutMs) && requestedTimeoutMs > 0 ? requestedTimeoutMs : 30000
        const requestDeadline = Date.now() + timeoutMs
        const safeFileName = String(file.name || '').replace(/[\u0000-\u001f\u007f]/g, ' ').slice(0, 255)
        const confirmOutcome = await (pendingConfirm
          ? joinParseDocumentConfirm(requestId, safeFileName)
          : openHostedConfirm({
            requestId,
            title: t('common.confirm'),
            message: '',
            fileName: safeFileName,
            testIdPrefix: 'parse-document-confirm',
            kind: 'parseDocument',
          }))
        // No dialog deadline here: the expired-deadline check below answers.
        if (!isCurrentRequest() || confirmOutcome === 'host_cancel' || confirmOutcome === 'timeout') {
          return
        }
        if (confirmOutcome === 'user_cancel') {
          respond({
            ok: false,
            error: 'Document parsing was cancelled by the user.',
            code: 'document_parse_permission_denied',
          })
          return
        }
        if (requestDeadline - Date.now() <= 0) {
          respond({ ok: false, error: 'Document parsing timed out.', code: 'document_parse_timeout' })
          return
        }
        const controller = new AbortController()
        hostedDocumentControllers.set(requestId, controller)
        // Time spent waiting for a parse slot counts toward the same deadline.
        const timeoutId = window.setTimeout(() => controller.abort('timeout'), requestDeadline - Date.now())
        let releaseSlot: (() => void) | null = null
        try {
          releaseSlot = await acquireHostedDocumentParseSlot(controller.signal)
          // A slot can be granted just before this request is aborted too
          // (abortAllHostedRequests aborts one request after another).
          if (!releaseSlot || controller.signal.aborted) {
            if (controller.signal.reason === 'timeout') {
              respond({ ok: false, error: 'Document parsing timed out.', code: 'document_parse_timeout' })
            }
            return
          }
          const remainingTimeoutMs = requestDeadline - Date.now()
          if (remainingTimeoutMs <= 0) {
            respond({ ok: false, error: 'Document parsing timed out.', code: 'document_parse_timeout' })
            return
          }
          const parsed = await parseHostedDocument(file, { timeoutMs: remainingTimeoutMs, signal: controller.signal })
          if (!parsed?.document) throw new Error('Document parser returned an invalid response.')
          respond({ ok: true, result: parsed.document })
        } catch (caught: any) {
          if (controller.signal.aborted && controller.signal.reason === 'timeout') {
            respond({ ok: false, error: 'Document parsing timed out.', code: 'document_parse_timeout' })
            return
          }
          if (controller.signal.aborted) return
          throw caught
        } finally {
          releaseSlot?.()
          window.clearTimeout(timeoutId)
          if (hostedDocumentControllers.get(requestId) === controller) {
            hostedDocumentControllers.delete(requestId)
          }
        }
      } finally {
        activeHostedDocumentRequests.delete(requestId)
      }
      return
    }
    if (method === 'confirm') {
      if (!userInitiated) {
        respond({
          ok: false,
          error: 'Action confirmation must be started by a user action.',
          code: 'action_confirm_not_user_initiated',
        })
        return
      }
      if (pendingHostedConfirm.value) {
        respond({ ok: false, error: t('plugins.ui.actionConfirmPending'), code: 'action_confirm_pending' })
        return
      }
      const rawMessage = data.payload?.message
      const message = typeof rawMessage === 'string' && rawMessage.trim()
        ? rawMessage.slice(0, MAX_HOSTED_CONFIRM_MESSAGE_CHARS)
        : t('plugins.ui.actionConfirmDefault')
      // Close the dialog a little before the panel's own request timeout so
      // the panel receives a real answer instead of a lost response.
      const requestedTimeoutMs = Number(data.timeoutMs)
      const dialogMs = Number.isFinite(requestedTimeoutMs) && requestedTimeoutMs > 0
        ? Math.min(MAX_HOSTED_CONFIRM_MS, Math.max(1000, requestedTimeoutMs - HOSTED_CONFIRM_RESPONSE_MARGIN_MS))
        : DEFAULT_HOSTED_CONFIRM_MS
      const outcome = await openHostedConfirm({
        requestId,
        title: t('plugins.ui.actionConfirmTitle', { plugin: props.pluginId }),
        message,
        testIdPrefix: 'action-confirm',
        kind: 'action',
        deadline: Date.now() + dialogMs,
      })
      if (!isCurrentRequest() || outcome === 'host_cancel') return
      if (outcome === 'timeout') {
        const timeoutMessage = t('plugins.ui.actionConfirmTimeout')
        showHostMessage('warning', timeoutMessage)
        respond({ ok: false, error: timeoutMessage, code: 'action_confirm_timeout' })
        return
      }
      respond({ ok: true, result: { confirmed: outcome === 'confirm' } })
      return
    }
    respond({ ok: false, error: `Unsupported hosted surface method: ${method}` })
  } catch (caught: any) {
    const bridgeError = normalizeHostedBridgeError(caught)
    respond({
      ok: false,
      error: bridgeError.message,
      code: bridgeError.code,
      details: {
        surface: `${props.surface.kind}:${props.surface.id}`,
        method,
        actionId: actionId || undefined,
        cause: bridgeError.details,
      },
      status: bridgeError.status,
    })
  }
}

async function refreshContext() {
  if (props.surface.mode !== 'hosted-tsx' || !componentMounted || !hostedDocument.value) return
  const requestGeneration = hostedRequestGeneration
  const context = await readContextInOrder()
  if (!componentMounted || requestGeneration !== hostedRequestGeneration) return
  const targetOrigin = trustedIframeOrigin.value === 'null' ? '*' : trustedIframeOrigin.value
  iframeRef.value?.contentWindow?.postMessage({
    type: 'neko-hosted-surface-context',
    context,
  }, targetOrigin)
}

onMounted(() => {
  componentMounted = true
  document.addEventListener('fullscreenchange', handleFullscreenChange)
  window.addEventListener('message', handleMessage)
  loadHostedTsx()
})

onBeforeUnmount(() => {
  componentMounted = false
  document.removeEventListener('fullscreenchange', handleFullscreenChange)
  clearLoadDelay()
  loadPhase.value = 'idle'
  sourceController?.abort('surface-disposed')
  sourceController = null
  currentLoadId += 1
  hostedRequestGeneration += 1
  abortAllHostedRequests('surface-disposed')
  window.removeEventListener('message', handleMessage)
})

watch(
  // Restart the static message queue whenever its document is replaced.
  () => [props.pluginId, props.surface.mode, surfaceUrl.value, staticDocumentSandbox.value],
  () => {
    staticSurfaceReady.value = false
    pendingStaticSurfaceMessages.length = 0
  },
)

watch(
  () => [
    props.pluginId,
    props.surface.kind,
    props.surface.id,
    props.surface.mode,
    props.surface.entry,
    props.surface.available,
    surfaceUrl.value,
    staticDocumentSandbox.value,
  ],
  (current, previous) => {
    // Metadata refresh replaces surface objects even when the document identity
    // is unchanged. A newly allocated watch tuple is not a document change.
    if (current.every((value, index) => Object.is(value, previous[index]))) return
    documentLocale.value = null
    void loadHostedTsx()
  },
  { flush: 'sync' },
)

watch(
  shouldRenderExternalIframe,
  (visible, wasVisible) => {
    if (!visible && wasVisible) {
      staticSurfaceReady.value = false
      pendingStaticSurfaceMessages.length = 0
      if (props.surface.mode === 'service') {
        display.invalidateDocument()
        error.value = ''
        runtimeError.value = ''
        runtimeErrorFatal.value = false
        abortAllHostedRequests('service-stopped')
      }
    }
  },
)

watch(
  () => [props.pluginId, props.surface.mode, isPluginRunning.value] as const,
  ([pluginId, mode, running], [prevPluginId, prevMode, wasRunning]) => {
    if (mode === 'service' && pluginId === prevPluginId && mode === prevMode && running && !wasRunning) {
      error.value = ''
      runtimeError.value = ''
      runtimeErrorFatal.value = false
      iframeKey.value += 1
    }
  },
)

watch(
  () => [locale.value, props.surface.mode, props.pluginId, props.surface.id, props.surface.entry, surfaceTitle.value],
  (current, previous) => {
    if (current.slice(1, 5).some((value, index) => !Object.is(value, previous[index + 1]))) return
    const localeChanged = !Object.is(current[0], previous[0])
    if (!localeChanged && Object.is(current[5], previous[5])) return
    // Static and service plugin documents cannot receive the hosted locale handshake.
    // Reload them when the app locale changes, matching the old full-page
    // reload behavior while keeping the rest of the app mounted. Their title
    // only lives on the iframe attribute, so a title change needs no reload.
    if (isExternalIframeMode.value) {
      if (!localeChanged) return
      hostedRequestGeneration += 1
      abortAllHostedRequests('service-reload')
      display.invalidateDocument()
      staticSurfaceReady.value = false
      pendingStaticSurfaceMessages.length = 0
      iframeKey.value += 1
      return
    }
    // Markdown is read-only, so there is no work to protect: follow the app
    // locale and the localized title. Hosted TSX keeps its document until the
    // user applies the new language.
    if (!hostedDocument.value || props.surface.mode === 'markdown') void loadHostedTsx()
  },
  { flush: 'sync' },
)

async function applyDocumentLocale() {
  const generation = hostedRequestGeneration
  try {
    await ElMessageBox.confirm(t('common.surfaceApplyLanguageConfirm'), t('common.warning'), { type: 'warning' })
  } catch { return }
  if (!componentMounted || generation !== hostedRequestGeneration) return
  void loadHostedTsx()
}

watch(
  () => [props.active, props.activationRevision] as const,
  () => postActivation(),
)

defineExpose({
  sendSurfaceMessage,
  refreshContext,
})
</script>

<style scoped>
.hosted-surface-frame {
  position: relative;
  display: flex;
  flex-direction: column;
  width: 100%;
  min-height: 0;
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
  overflow: hidden;
}

.hosted-surface-frame:fullscreen { height: 100% !important; background: var(--nk-surface-solid); }
.plugin-display-exit { flex: none; padding: 6px 10px; text-align: right; background: var(--nk-surface-solid); border-bottom: 1px solid var(--nk-line); }

.hosted-surface-frame__locale-notice {
  position: absolute;
  bottom: var(--nk-s-2);
  right: var(--nk-s-2);
  z-index: 1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  max-width: calc(100% - 16px);
  padding: var(--nk-s-2) var(--nk-s-3);
  border: var(--nk-stroke) solid var(--nk-line-strong);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-solid);
  box-shadow: var(--nk-shadow-2);
  color: var(--nk-ink);
  font-size: var(--nk-fs-xs);
}

.hosted-surface-frame__runtime-alert {
  flex-shrink: 0;
  margin: var(--nk-s-3);
}

.hosted-surface-frame__iframe {
  flex: 1;
  width: 100%;
  height: 100%;
  min-height: 0;
  border: none;
  display: block;
}

.hosted-surface-frame__placeholder {
  flex: 1;
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: safe center;
  overflow: auto;
  gap: var(--nk-s-3);
  padding: var(--nk-s-8);
  text-align: center;
  color: var(--nk-ink-2);
}

.hosted-surface-frame__placeholder > * {
  /* Wrapped hints/actions must keep their content height in short panels.
     Safe centering lets overflow start at the top and remain scrollable. */
  flex-shrink: 0;
}

.hosted-surface-frame__placeholder h3 {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
}

.hosted-surface-frame__placeholder p {
  max-width: 520px;
  margin: 0;
  line-height: 1.7;
}

.hosted-surface-frame__icon {
  color: var(--nk-primary-ink);
}

.hosted-surface-frame__slow-message {
  min-height: 3.4em;
}

.hosted-surface-frame__load-actions {
  min-height: 32px;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--nk-s-2);
}

.hosted-surface-frame__load-actions .el-button + .el-button {
  margin-left: 0;
}

.hosted-surface-frame__placeholder.is-unavailable .hosted-surface-frame__icon {
  color: var(--nk-warn);
}

.hosted-surface-frame__meta {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--nk-s-2);
}

.hosted-surface-frame__confirm-message {
  margin: 0;
  line-height: 1.6;
  color: var(--nk-ink);
  word-break: break-word;
}

.hosted-surface-frame__confirm-files {
  margin: var(--nk-s-2) 0 0;
  padding-left: var(--nk-s-5);
  max-height: 160px;
  overflow-y: auto;
  line-height: 1.6;
  color: var(--nk-ink-2);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  word-break: break-all;
}
</style>
