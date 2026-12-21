<template>
  <div class="commission-detail" data-testid="commission-detail">
    <div class="top-bar">
      <el-button size="small" data-testid="commission-detail-back" @click="goBack">
        <NekoIcon :icon="iconChevLeft" /><span class="nk-capbox">{{ t('power.commissions.detail.back') }}</span>
      </el-button>
      <span class="grow" />
      <el-button
        v-if="familiarSessionId"
        size="small"
        data-testid="commission-detail-open-familiar"
        @click="openFamiliar"
      >
        {{ t('power.commissions.openFamiliar') }}
      </el-button>
      <el-button
        v-if="detail && !isOver(detail.status)"
        size="small"
        :loading="busy === 'stop'"
        :disabled="busy !== ''"
        data-testid="commission-detail-stop"
        @click="stop"
      >
        {{ t('power.space.familiars.stop') }}
      </el-button>
      <el-button size="small" :loading="loading" data-testid="commission-detail-refresh" @click="refreshAll">
        {{ t('power.commissions.detail.refresh') }}
      </el-button>
    </div>

    <el-alert
      v-if="error"
      :title="error"
      type="error"
      :closable="false"
      show-icon
      class="block"
      data-testid="commission-detail-error"
    >
      <template #default>
        <button
          type="button"
          class="mini-btn"
          data-testid="commission-detail-retry-refresh"
          @click="refreshAll"
        >
          {{ t('power.commissions.detail.refresh') }}
        </button>
      </template>
    </el-alert>
    <el-alert
      v-if="answered"
      :title="answered"
      type="warning"
      show-icon
      class="block"
      data-testid="commission-detail-answer-note"
      @close="answered = ''"
    />

    <p v-if="loading && !detail" class="muted pad" data-testid="commission-detail-loading">
      {{ t('power.commissions.detail.loading') }}
    </p>
    <p v-else-if="!loading && !detail && !error" class="muted pad" data-testid="commission-detail-not-found">
      {{ t('power.commissions.detail.notFound') }}
    </p>

    <template v-if="detail">
      <header class="detail-header">
        <div class="title-row">
          <h1 data-testid="commission-detail-title">{{ detail.title || detail.id }}</h1>
          <span class="state" :class="`state--${detail.status}`" data-testid="commission-detail-status">
            {{ statusName(detail.status) }}
          </span>
        </div>
        <dl class="meta-grid">
          <div v-if="familiarLabel">
            <dt>{{ t('power.commissions.detail.meta.familiar') }}</dt>
            <dd>
              {{ familiarLabel }}
              <span v-if="familiarLevelBadge" class="level-badge">{{ familiarLevelBadge }}</span>
            </dd>
          </div>
          <div>
            <dt>{{ t('power.commissions.detail.meta.project') }}</dt>
            <dd>{{ detail.project || t('power.home.loose') }}</dd>
          </div>
          <div v-if="startedLabel">
            <dt>{{ t('power.commissions.detail.meta.started') }}</dt>
            <dd class="num">{{ startedLabel }}</dd>
          </div>
          <div v-if="durationLabel">
            <dt>{{ t('power.commissions.detail.meta.duration') }}</dt>
            <dd class="num">{{ durationLabel }}</dd>
          </div>
          <div v-if="usageSummary">
            <dt>{{ t('power.commissions.detail.meta.usage') }}</dt>
            <dd class="num" data-testid="commission-detail-usage">{{ usageSummary }}</dd>
          </div>
        </dl>
      </header>

      <AskBox
        v-if="detail.ask"
        class="block"
        :ask="detail.ask"
        :busy="busy"
        :no-note="detail.route === 'plugin'"
        :place="detail.id"
        @answer="answer"
      />

      <div v-if="detail.status === 'working' && detail.route === 'task_agent'" class="say block">
        <el-input
          v-model="sentence"
          :placeholder="t('power.space.familiars.say')"
          data-testid="commission-detail-say"
          @keydown="enterKey.down"
          @keyup.enter="enterKey.up(tell)"
        />
        <el-button
          type="primary"
          :loading="busy === 'tell'"
          :disabled="!sentence.trim() || busy !== ''"
          data-testid="commission-detail-send"
          @click="tell"
        >
          {{ t('power.space.familiars.send') }}
        </el-button>
        <el-tooltip :content="t('power.space.familiars.redirectHint')" placement="top">
          <el-button
            :loading="busy === 'redirect'"
            :disabled="!sentence.trim() || busy !== ''"
            data-testid="commission-detail-redirect"
            @click="redirect"
          >
            {{ t('power.space.familiars.redirect') }}
          </el-button>
        </el-tooltip>
        <el-tooltip :content="t('power.space.familiars.sideAskHint')" placement="top">
          <el-button
            plain
            :loading="busy === 'ephemeral'"
            :disabled="!sentence.trim() || busy !== ''"
            data-testid="commission-detail-side-ask"
            @click="askSide"
          >
            {{ t('power.space.familiars.sideAsk') }}
          </el-button>
        </el-tooltip>
      </div>
      <p v-if="note" class="muted block" role="status">{{ note }}</p>
      <div v-if="sideAnswer" class="side-answer block" data-testid="commission-detail-side-answer">
        <div class="side-answer-head">
          <span class="muted">{{ t('power.space.familiars.sideAnswerLabel') }}</span>
          <button type="button" class="side-close" :aria-label="t('common.close')" :title="t('common.close')" @click="sideAnswer = ''">
            <NekoIcon :icon="iconX" class="side-close__icon" />
          </button>
        </div>
        <p class="text">{{ sideAnswer }}</p>
      </div>

      <nav class="tab-bar" role="tablist" data-testid="commission-detail-tabs">
        <button
          v-for="tabName in TABS"
          :id="`commission-tab-${tabName}`"
          :key="tabName"
          :ref="(el) => setTabButtonRef(tabName, el as HTMLButtonElement | null)"
          type="button"
          role="tab"
          class="tab-btn"
          :class="{ active: activeTab === tabName }"
          :aria-selected="activeTab === tabName"
          :aria-controls="`commission-panel-${tabName}`"
          :tabindex="activeTab === tabName ? 0 : -1"
          :data-tab="tabName"
          :data-testid="`commission-tab-${tabName}`"
          @click="selectTab(tabName)"
          @keydown="handleTabKeydown($event, tabName)"
        >
          {{ t(`power.commissions.detail.tabs.${tabName}`) }}
          <span v-if="tabBadge(tabName)" class="tab-badge">{{ tabBadge(tabName) }}</span>
        </button>
      </nav>

      <!-- 1. Overview: full report (<=256 KB) -->
      <section
        id="commission-panel-overview"
        role="tabpanel"
        aria-labelledby="commission-tab-overview"
        :hidden="activeTab !== 'overview'"
        tabindex="0"
        class="panel"
        data-testid="commission-panel-overview"
      >
        <template v-if="activeTab === 'overview'">
        <div v-if="detail.dispatch_text || detail.user_text" class="section">
          <h2>{{ t('power.commissions.detail.overview.dispatchHeading') }}</h2>
          <pre class="plain-block">{{ detail.dispatch_text || detail.user_text }}</pre>
        </div>

        <div class="section">
          <div class="section-head">
            <h2>{{ t('power.commissions.detail.overview.resultHeading') }}</h2>
            <div v-if="fullResultText" class="section-actions">
              <button
                type="button"
                class="mini-btn"
                data-testid="overview-toggle-raw"
                @click="overviewRaw = !overviewRaw"
              >
                {{ overviewRaw ? t('power.commissions.detail.overview.rendered') : t('power.commissions.detail.overview.raw') }}
              </button>
              <button
                type="button"
                class="mini-btn"
                data-testid="overview-copy-result"
                @click="copyText(fullResultText, 'overview')"
              >
                {{ copiedKey === 'overview' ? t('power.commissions.detail.overview.copied') : t('power.commissions.detail.overview.copy') }}
              </button>
            </div>
          </div>

          <el-alert
            v-if="detail.full_result_truncated"
            :title="t('power.commissions.detail.overview.truncatedNotice')"
            type="warning"
            :closable="false"
            show-icon
            class="block"
            data-testid="overview-truncated"
          />

          <p v-if="!fullResultText" class="muted">{{ t('power.commissions.detail.overview.emptyResult') }}</p>
          <pre v-else-if="overviewRaw" class="plain-block" data-testid="overview-result-raw">{{ fullResultText }}</pre>
          <!-- eslint-disable-next-line vue/no-v-html -->
          <div v-else class="markdown-body" data-testid="overview-result-markdown" v-html="renderedFullResult" />
        </div>

        <p v-if="statusReasonText" class="muted section overview-reason" data-testid="overview-reason">
          <strong>{{ t('power.commissions.reason') }}</strong> {{ statusReasonText }}
        </p>

        <div v-if="landedFilePaths.length" class="section" data-testid="overview-landed-files">
          <div class="section-head">
            <h2>{{ t('power.commissions.detail.overview.landedHeading', { count: landedFilePaths.length }) }}</h2>
            <button
              v-if="detail.has_diff"
              type="button"
              class="mini-btn"
              @click="selectTab('diff')"
            >
              <span class="nk-capbox">{{ t('power.commissions.detail.overview.viewDiff') }}</span><NekoIcon :icon="iconChevRight" class="mini-btn__icon" />
            </button>
          </div>
          <ul class="file-chips">
            <li v-for="filePath in landedFilePaths" :key="filePath" class="file-chip">{{ filePath }}</li>
          </ul>
        </div>

        <div v-if="detail.has_plan || detail.has_diff || (detail.artifact_count ?? 0) > 0" class="quick-links">
          <el-button v-if="detail.has_diff" size="small" plain @click="selectTab('diff')">
            {{ t('power.commissions.detail.overview.viewDiff') }}
          </el-button>
          <el-button v-if="detail.has_plan" size="small" plain @click="selectTab('plan')">
            {{ t('power.commissions.detail.overview.viewPlan') }}
          </el-button>
          <el-button v-if="(detail.artifact_count ?? 0) > 0" size="small" plain @click="selectTab('artifacts')">
            {{ t('power.commissions.detail.overview.viewArtifacts', { count: detail.artifact_count }) }}
          </el-button>
        </div>
        </template>
      </section>

      <!-- 2. Trace: Ledger.events -->
      <section
        id="commission-panel-trace"
        role="tabpanel"
        aria-labelledby="commission-tab-trace"
        :hidden="activeTab !== 'trace'"
        tabindex="0"
        class="panel"
        data-testid="commission-panel-trace"
      >
        <template v-if="activeTab === 'trace'">
        <el-alert v-if="traceError" :title="traceError" type="error" :closable="false" show-icon class="block" />
        <p v-if="traceLoading && !traceItems.length" class="muted">{{ t('power.commissions.detail.loading') }}</p>
        <p v-else-if="!traceItems.length" class="muted" data-testid="trace-empty">
          {{ t('power.commissions.detail.trace.empty') }}
        </p>
        <ol v-else class="trace-list" data-testid="trace-list">
          <li v-for="ev in traceItems" :key="ev.seq" class="trace-item" :data-event-seq="ev.seq">
            <div class="trace-head">
              <span class="trace-seq num">#{{ ev.seq }}</span>
              <span class="trace-kind">{{ ev.kind }}</span>
              <span class="trace-time num muted">{{ formatTimestamp(ev.ts) }}</span>
              <span class="grow" />
              <button
                type="button"
                class="mini-btn"
                @click="toggleTracePayload(ev.seq)"
              >
                {{ expandedSeqs.has(ev.seq) ? t('power.commissions.detail.trace.hidePayload') : t('power.commissions.detail.trace.rawPayload') }}
              </button>
            </div>
            <p v-if="summarizeEvent(ev)" class="trace-summary">{{ summarizeEvent(ev) }}</p>
            <pre v-if="expandedSeqs.has(ev.seq)" class="plain-block trace-json">{{ formatJson(ev.payload) }}</pre>
          </li>
        </ol>
        <div v-if="traceHasMore" class="load-more">
          <el-button size="small" :loading="traceLoading" data-testid="trace-load-more" @click="loadMoreEvents">
            {{ t('power.commissions.detail.trace.loadMore') }}
          </el-button>
        </div>
        </template>
      </section>

      <!-- 3. Diff: per-file patch snapshot -->
      <section
        id="commission-panel-diff"
        role="tabpanel"
        aria-labelledby="commission-tab-diff"
        :hidden="activeTab !== 'diff'"
        tabindex="0"
        class="panel"
        data-testid="commission-panel-diff"
      >
        <template v-if="activeTab === 'diff'">
        <el-alert v-if="diffError" :title="diffError" type="error" :closable="false" show-icon class="block" />
        <p v-if="diffLoading && !diffSummary" class="muted">{{ t('power.commissions.detail.loading') }}</p>
        <div v-else-if="diffSummary && !diffSummary.available" class="empty-box" data-testid="diff-unavailable">
          <p class="text">{{ describeDiffUnavailable(diffSummary.reason) }}</p>
          <ul v-if="landedFilePaths.length" class="file-chips" data-testid="diff-unavailable-landed-files">
            <li v-for="filePath in landedFilePaths" :key="filePath" class="file-chip">{{ filePath }}</li>
          </ul>
          <el-button size="small" plain @click="selectTab('trace')">
            {{ t('power.commissions.detail.diff.goToTrace') }}
          </el-button>
        </div>
        <template v-else-if="diffSummary">
          <el-alert
            v-if="diffSummary.truncated"
            :title="t('power.commissions.detail.diff.truncatedNotice')"
            type="warning"
            :closable="false"
            show-icon
            class="block"
          />
          <p v-if="!diffSummary.files.length" class="muted">{{ t('power.commissions.detail.diff.reasonNoChanges') }}</p>
          <div v-else class="diff-layout">
            <aside class="diff-files" data-testid="diff-file-list">
              <button
                v-for="file in diffSummary.files"
                :key="file.path"
                type="button"
                class="diff-file-btn"
                :class="{ active: selectedDiffFile === file.path }"
                :data-diff-file="file.path"
                @click="selectDiffFile(file)"
              >
                <span class="diff-file-path">{{ file.path }}</span>
                <span class="diff-file-stats num">
                  <span v-if="file.binary" class="stat-bin">BIN</span>
                  <template v-else>
                    <span v-if="typeof file.additions === 'number'" class="stat-add">+{{ file.additions }}</span>
                    <span v-if="typeof file.deletions === 'number'" class="stat-del">-{{ file.deletions }}</span>
                  </template>
                </span>
              </button>
            </aside>
            <div class="diff-viewer" data-testid="diff-viewer">
              <p v-if="!selectedDiffFile" class="muted">{{ t('power.commissions.detail.diff.selectFile') }}</p>
              <p v-else-if="selectedFileIsBinary" class="muted" data-testid="diff-binary-note">
                {{ t('power.commissions.detail.diff.binaryFile', { size: formatBytes(selectedFileMeta?.size_bytes) }) }}
              </p>
              <p v-else-if="fileDiffLoading" class="muted">{{ t('power.commissions.detail.loading') }}</p>
              <el-alert v-else-if="fileDiffError" :title="fileDiffError" type="error" :closable="false" show-icon />
              <template v-else-if="activeFileDiff">
                <el-alert
                  v-if="activeFileDiff.truncated"
                  :title="t('power.commissions.detail.diff.fileTruncated')"
                  type="warning"
                  :closable="false"
                  show-icon
                  class="block"
                />
                <p v-if="!activeFileDiff.patch" class="muted">{{ t('power.commissions.detail.diff.emptyPatch') }}</p>
                <div v-else class="diff-lines" data-testid="diff-patch-lines">
                  <div
                    v-for="(line, index) in parsedDiffLines"
                    :key="index"
                    class="diff-line"
                    :class="`is-${line.kind}`"
                  >{{ line.text }}</div>
                </div>
              </template>
            </div>
          </div>
        </template>
        </template>
      </section>

      <!-- 4. Plan: persisted plan.md -->
      <section
        id="commission-panel-plan"
        role="tabpanel"
        aria-labelledby="commission-tab-plan"
        :hidden="activeTab !== 'plan'"
        tabindex="0"
        class="panel"
        data-testid="commission-panel-plan"
      >
        <template v-if="activeTab === 'plan'">
        <el-alert v-if="planError" :title="planError" type="error" :closable="false" show-icon class="block" />
        <p v-if="planLoading && !planView" class="muted">{{ t('power.commissions.detail.loading') }}</p>
        <p v-else-if="planView && !planView.available" class="muted" data-testid="plan-unavailable">
          {{ t('power.commissions.detail.plan.unavailable') }}
        </p>
        <template v-else-if="planView">
          <div class="section-head">
            <span class="muted" data-testid="plan-approval-status">
              {{ planView.approved_at
                ? t('power.commissions.detail.plan.approvedAt', { time: formatTimestamp(planView.approved_at) })
                : t('power.commissions.detail.plan.pendingApproval') }}
            </span>
            <div class="section-actions">
              <button type="button" class="mini-btn" @click="planRaw = !planRaw">
                {{ planRaw ? t('power.commissions.detail.overview.rendered') : t('power.commissions.detail.overview.raw') }}
              </button>
              <button
                type="button"
                class="mini-btn"
                data-testid="plan-copy"
                @click="copyText(planView.content, 'plan')"
              >
                {{ copiedKey === 'plan' ? t('power.commissions.detail.overview.copied') : t('power.commissions.detail.overview.copy') }}
              </button>
            </div>
          </div>
          <el-alert
            v-if="planView.truncated"
            :title="t('power.commissions.detail.plan.truncatedNotice')"
            type="warning"
            :closable="false"
            show-icon
            class="block"
          />
          <pre v-if="planRaw" class="plain-block" data-testid="plan-raw">{{ planView.content }}</pre>
          <!-- eslint-disable-next-line vue/no-v-html -->
          <div v-else class="markdown-body" data-testid="plan-markdown" v-html="renderedPlan" />
        </template>
        </template>
      </section>

      <!-- 5. Artifacts: validated media gallery -->
      <section
        id="commission-panel-artifacts"
        role="tabpanel"
        aria-labelledby="commission-tab-artifacts"
        :hidden="activeTab !== 'artifacts'"
        tabindex="0"
        class="panel"
        data-testid="commission-panel-artifacts"
      >
        <template v-if="activeTab === 'artifacts'">
        <el-alert v-if="artifactsError" :title="artifactsError" type="error" :closable="false" show-icon class="block" />
        <p v-if="artifactsLoading && !artifactsLoaded" class="muted">{{ t('power.commissions.detail.loading') }}</p>
        <p v-else-if="!artifactItems.length" class="muted" data-testid="artifacts-empty">
          {{ t('power.commissions.detail.artifacts.empty') }}
        </p>
        <div v-else class="artifact-grid" data-testid="artifacts-grid">
          <article
            v-for="item in artifactItems"
            :key="item.artifact_id"
            class="artifact-card"
            :data-artifact-id="item.artifact_id"
          >
            <div class="artifact-preview">
              <img
                v-if="item.exists && !brokenArtifacts.has(item.artifact_id) && isSafeImageMime(item.mime)"
                :src="resolveArtifactUrl(item)"
                :alt="item.caption || item.name"
                loading="lazy"
                @error="markArtifactBroken(item.artifact_id)"
              >
              <p
                v-else-if="!item.exists || brokenArtifacts.has(item.artifact_id)"
                class="muted artifact-missing"
                data-testid="artifact-missing"
              >
                {{ t('power.commissions.detail.artifacts.missing') }}
              </p>
              <p v-else class="muted artifact-missing">
                {{ t('power.commissions.detail.artifacts.nonPreviewable', { mime: item.mime || 'application/octet-stream' }) }}
              </p>
            </div>
            <div class="artifact-meta">
              <strong class="artifact-name">{{ item.name }}</strong>
              <span class="muted num">{{ item.mime }}<template v-if="item.size_bytes"> · {{ formatBytes(item.size_bytes) }}</template></span>
              <p v-if="item.caption" class="artifact-caption">{{ item.caption }}</p>
            </div>
          </article>
        </div>
        </template>
      </section>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { iconChevLeft, iconChevRight, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import {
  askEphemeralCommission,
  getCommissionArtifactContentUrl,
  getCommissionArtifacts,
  getCommissionDetail,
  getCommissionDiff,
  getCommissionEvents,
  getCommissionFileDiff,
  getCommissionPlan,
  redirectCommission,
  stopCommission,
  tellCommission,
} from '@/api/console'
import type {
  CommissionArtifactItem,
  CommissionDetail,
  CommissionDiffFileSummary,
  CommissionDiffSummary,
  CommissionEventItem,
  CommissionFileDiff,
  CommissionPlanView,
} from '@/api/console'
import AskBox from '@/components/power/AskBox.vue'
import { answeringAs, describeAnswerError, rememberAsks, saysSomething } from '@/components/power/ask'
import type { GivenAnswer } from '@/components/power/ask'
import { sendAnswer } from '@/components/power/useAskAnswers'
import { clockTime } from '@/components/power/colony/activity'
import { describeConsoleError, formatDuration, formatTokens } from '@/components/power/powerFormat'
import type { CommissionDetailTab } from '@/powerDeepLink'
import { API_BASE_URL } from '@/utils/constants'
import { useEnterKey } from '@/utils/enterKey'

const TABS: CommissionDetailTab[] = ['overview', 'trace', 'diff', 'plan', 'artifacts']
const VALID_TABS = new Set<string>(TABS)
const OVER_STATUSES = new Set(['done', 'completed', 'failed', 'cancelled'])
const SAFE_IMAGE_MIMES = new Set([
  'image/png',
  'image/jpeg',
  'image/jpg',
  'image/webp',
  'image/gif',
  'image/bmp',
  'image/avif',
])

const { t, te } = useI18n()
const route = useRoute()
const router = useRouter()
rememberAsks()

const commissionId = computed(() => String(route.params.id || '').trim())
const activeTab = computed<CommissionDetailTab>(() => {
  const raw = typeof route.query.tab === 'string' ? route.query.tab : 'overview'
  return VALID_TABS.has(raw) ? (raw as CommissionDetailTab) : 'overview'
})

const loading = ref(false)
const error = ref('')
const detail = ref<CommissionDetail | null>(null)
const overviewRaw = ref(false)
const planRaw = ref(false)
const copiedKey = ref('')
let copyResetTimer: ReturnType<typeof setTimeout> | null = null

// Ask / steer / stop controls
const sentence = ref('')
const enterKey = useEnterKey()
let draft = 0
watch(sentence, () => { draft += 1 }, { flush: 'sync' })
const busy = ref('')
const note = ref('')
const answered = ref('')
const sideAnswer = ref('')

// Trace tab state
const traceLoading = ref(false)
const traceError = ref('')
const traceLoaded = ref(false)
const traceItems = ref<CommissionEventItem[]>([])
const traceNextAfter = ref<number | null>(null)
const traceHasMore = ref(false)
const expandedSeqs = ref<Set<number>>(new Set())

// Diff tab state
const diffLoading = ref(false)
const diffError = ref('')
const diffSummary = ref<CommissionDiffSummary | null>(null)
const selectedDiffFile = ref('')
const fileDiffLoading = ref(false)
const fileDiffError = ref('')
const activeFileDiff = ref<CommissionFileDiff | null>(null)

// Plan tab state
const planLoading = ref(false)
const planError = ref('')
const planView = ref<CommissionPlanView | null>(null)

// Artifacts tab state
const artifactsLoading = ref(false)
const artifactsError = ref('')
const artifactsLoaded = ref(false)
const artifactItems = ref<CommissionArtifactItem[]>([])
const brokenArtifacts = ref<Set<string>>(new Set())

let detailTurn = 0
let traceTurn = 0
let diffTurn = 0
let fileDiffTurn = 0
let planTurn = 0
let artifactsTurn = 0
let actionSeq = 0

function renderSafeMarkdown(source: string): string {
  if (!source) return ''
  try {
    const html = marked.parse(source, { gfm: true, breaks: true, async: false }) as string
    return DOMPurify.sanitize(html, {
      FORBID_TAGS: ['script', 'iframe', 'object', 'embed', 'svg', 'math', 'style'],
      FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover'],
    })
  } catch {
    return ''
  }
}

const fullResultText = computed(() => {
  const item = detail.value
  if (!item) return ''
  return (item.full_result ?? item.result ?? '').trim()
})
const renderedFullResult = computed(() => renderSafeMarkdown(fullResultText.value))
const statusReasonText = computed(() => (detail.value?.status_reason ?? detail.value?.reason ?? '').trim())
const renderedPlan = computed(() => renderSafeMarkdown(planView.value?.content || ''))

const familiarSessionId = computed(() => detail.value?.session_id || detail.value?.familiar?.session_id || '')

const familiarLabel = computed(() => {
  const item = detail.value
  if (!item) return ''
  if (item.familiar?.title) return item.familiar.title
  if (item.session) {
    const presetKey = `power.home.presets.${item.session.preset}`
    const kind = te(presetKey) ? t(presetKey) : item.session.preset
    return item.session.title || item.session.name || kind
  }
  if (item.familiar?.preset) {
    const presetKey = `power.home.presets.${item.familiar.preset}`
    return te(presetKey) ? t(presetKey) : item.familiar.preset
  }
  if (item.plugin_id) return t('power.commissions.byPlugin', { plugin: item.plugin_id })
  return ''
})

const familiarLevelBadge = computed(() => {
  const fam = detail.value?.familiar
  if (!fam) return ''
  const level = fam.leveled ? (fam.reached ?? fam.level) : fam.level
  if (typeof level !== 'number') return ''
  return fam.leveled ? `Lv.${level} ↑` : `Lv.${level}`
})

const startedLabel = computed(() => {
  const at = detail.value?.started_at ?? detail.value?.created_at
  return typeof at === 'number' ? formatTimestamp(at) : ''
})

const durationLabel = computed(() => {
  const start = detail.value?.started_at
  if (typeof start !== 'number') return ''
  const end = typeof detail.value?.ended_at === 'number' ? detail.value.ended_at : Date.now() / 1000
  return formatDuration(Math.max(0, end - start))
})

const landedFilePaths = computed<string[]>(() => {
  const raw = detail.value?.landed_files
  if (!Array.isArray(raw)) return []
  const seen = new Set<string>()
  const paths: string[] = []
  for (const item of raw) {
    const path = typeof item === 'string'
      ? item.trim()
      : (typeof item?.path === 'string' ? item.path.trim() : '')
    if (path && !seen.has(path)) {
      seen.add(path)
      paths.push(path)
    }
  }
  return paths
})

const usageSummary = computed(() => {
  const u = detail.value?.usage
  if (!u) return ''
  const input = u.tokens_in ?? u.input
  const output = u.tokens_out ?? u.output
  const cacheRead = u.tokens_cache_read ?? u.cache_read ?? 0
  const cacheWrite = u.tokens_cache_write ?? u.cache_write ?? 0
  if (typeof u.requests === 'number' && typeof input === 'number' && typeof output === 'number') {
    const totalInput = input + cacheRead + cacheWrite
    return t('power.commissions.usage', {
      requests: u.requests,
      input: formatTokens(totalInput),
      cached: formatTokens(cacheRead),
      output: formatTokens(output),
    })
  }
  if (typeof u.tokens === 'number' && u.tokens > 0) {
    return formatTokens(u.tokens)
  }
  return ''
})

const selectedFileMeta = computed<CommissionDiffFileSummary | null>(() => {
  if (!selectedDiffFile.value || !diffSummary.value) return null
  return diffSummary.value.files.find((f) => f.path === selectedDiffFile.value) ?? null
})
const selectedFileIsBinary = computed(() => selectedFileMeta.value?.binary === true)

const parsedDiffLines = computed(() => {
  const patch = activeFileDiff.value?.patch || ''
  if (!patch) return []
  let inHunk = false
  return patch.replace(/\r\n/g, '\n').split('\n').map((line) => {
    if (line.startsWith('diff --git')) {
      inHunk = false
      return { kind: 'meta', text: line }
    }
    if (line.startsWith('@@')) {
      inHunk = true
      return { kind: 'hunk', text: line }
    }
    if (!inHunk && (line.startsWith('+++') || line.startsWith('---'))) {
      return { kind: 'meta', text: line }
    }
    if (line.startsWith('+')) return { kind: 'add', text: line }
    if (line.startsWith('-')) return { kind: 'del', text: line }
    return { kind: 'ctx', text: line }
  })
})

function isOver(status: string): boolean {
  return OVER_STATUSES.has(status)
}

function statusName(name: string): string {
  const normalized = name === 'completed' ? 'done' : name
  const key = `power.commissions.statuses.${normalized}`
  return te(key) ? t(key) : name
}

function formatTimestamp(ts: number): string {
  if (!Number.isFinite(ts)) return ''
  const date = new Date(ts * 1000)
  const today = new Date().toDateString() === date.toDateString()
  return today
    ? clockTime(ts)
    : `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')} ${clockTime(ts)}`
}

function formatBytes(bytes: number | null | undefined): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function tabBadge(tabName: CommissionDetailTab): string {
  const item = detail.value
  if (!item) return ''
  if (tabName === 'diff' && item.has_diff) return String(landedFilePaths.value.length || '•')
  if (tabName === 'plan' && item.has_plan) return '•'
  if (tabName === 'artifacts' && (item.artifact_count ?? 0) > 0) return String(item.artifact_count)
  return ''
}

function summarizeEvent(ev: CommissionEventItem): string {
  const payload = ev.payload || {}
  const candidates = [
    payload.summary,
    payload.message,
    payload.text,
    payload.tool,
    payload.name,
    payload.status,
    payload.reason,
  ]
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim()) {
      const text = candidate.trim()
      return text.length > 220 ? `${text.slice(0, 220)}…` : text
    }
  }
  return ''
}

function formatJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function toggleTracePayload(seq: number) {
  const next = new Set(expandedSeqs.value)
  if (next.has(seq)) next.delete(seq)
  else next.add(seq)
  expandedSeqs.value = next
}

function describeDiffUnavailable(reason: string | null | undefined): string {
  if (reason === 'expired' || reason === 'expired_or_removed') {
    return t('power.commissions.detail.diff.reasonExpired')
  }
  if (reason === 'no_worktree' || reason === 'no_worktree_baseline' || reason === 'direct_edit') {
    return t('power.commissions.detail.diff.reasonNoWorktree')
  }
  if (reason === 'no_changes' || reason === 'unchanged') {
    return t('power.commissions.detail.diff.reasonNoChanges')
  }
  return t('power.commissions.detail.diff.unavailable')
}

function isSafeImageMime(mime: string | null | undefined): boolean {
  if (!mime) return false
  return SAFE_IMAGE_MIMES.has(mime.split(';')[0].trim().toLowerCase())
}

function resolveArtifactUrl(item: CommissionArtifactItem): string {
  const raw = typeof item.preview_url === 'string' ? item.preview_url.trim() : ''
  if (raw) {
    if (/^https?:\/\//i.test(raw)) return raw
    if (raw.startsWith('/')) return `${API_BASE_URL}${raw}`
  }
  return getCommissionArtifactContentUrl(commissionId.value, item.artifact_id)
}

function markArtifactBroken(artifactId: string) {
  const next = new Set(brokenArtifacts.value)
  next.add(artifactId)
  brokenArtifacts.value = next
}

async function copyText(text: string, key: string) {
  if (!navigator.clipboard || typeof navigator.clipboard.writeText !== 'function') {
    return
  }
  try {
    await navigator.clipboard.writeText(text)
    copiedKey.value = key
    if (copyResetTimer) clearTimeout(copyResetTimer)
    copyResetTimer = setTimeout(() => {
      copiedKey.value = ''
      copyResetTimer = null
    }, 1800)
  } catch {
    // Ignore clipboard rejection in restricted contexts without showing false "copied" state.
  }
}

function resetTabCaches() {
  traceTurn += 1
  diffTurn += 1
  fileDiffTurn += 1
  planTurn += 1
  artifactsTurn += 1

  traceLoading.value = false
  traceLoaded.value = false
  traceItems.value = []
  traceNextAfter.value = null
  traceHasMore.value = false
  traceError.value = ''
  expandedSeqs.value = new Set()

  diffLoading.value = false
  diffSummary.value = null
  diffError.value = ''
  selectedDiffFile.value = ''
  fileDiffLoading.value = false
  activeFileDiff.value = null
  fileDiffError.value = ''

  planLoading.value = false
  planView.value = null
  planError.value = ''

  artifactsLoading.value = false
  artifactsLoaded.value = false
  artifactItems.value = []
  artifactsError.value = ''
  brokenArtifacts.value = new Set()
}

async function loadDetail() {
  const id = commissionId.value
  const mine = ++detailTurn
  if (!id) {
    loading.value = false
    detail.value = null
    error.value = ''
    return
  }
  loading.value = true
  try {
    const res = await getCommissionDetail(id)
    if (mine !== detailTurn || commissionId.value !== id) return
    detail.value = res
    error.value = ''
  } catch (failure) {
    if (mine !== detailTurn || commissionId.value !== id) return
    error.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === detailTurn && commissionId.value === id) loading.value = false
  }
}

async function loadEvents(append = false) {
  const id = commissionId.value
  if (!id) return
  const mine = ++traceTurn
  traceLoading.value = true
  try {
    const page = await getCommissionEvents(
      id,
      append && traceNextAfter.value !== null ? { after: traceNextAfter.value } : {},
    )
    if (mine !== traceTurn || commissionId.value !== id) return
    traceItems.value = append ? traceItems.value.concat(page.items) : page.items
    traceNextAfter.value = page.next_after
    traceHasMore.value = Boolean(page.has_more)
    traceLoaded.value = true
    traceError.value = ''
  } catch (failure) {
    if (mine !== traceTurn || commissionId.value !== id) return
    traceError.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === traceTurn && commissionId.value === id) traceLoading.value = false
  }
}

function loadMoreEvents() {
  void loadEvents(true)
}

async function loadDiff() {
  const id = commissionId.value
  if (!id) return
  const mine = ++diffTurn
  diffLoading.value = true
  try {
    const res = await getCommissionDiff(id)
    if (mine !== diffTurn || commissionId.value !== id) return
    diffSummary.value = res
    diffError.value = ''
    if (!res.available || res.files.length === 0) {
      selectedDiffFile.value = ''
      activeFileDiff.value = null
      fileDiffError.value = ''
    } else {
      const matched = selectedDiffFile.value
        ? res.files.find((f) => f.path === selectedDiffFile.value) ?? null
        : null
      if (matched) {
        void selectDiffFile(matched)
      } else {
        selectedDiffFile.value = ''
        activeFileDiff.value = null
        fileDiffError.value = ''
        const firstTextFile = res.files.find((f) => !f.binary) ?? res.files[0]
        if (firstTextFile) void selectDiffFile(firstTextFile)
      }
    }
  } catch (failure) {
    if (mine !== diffTurn || commissionId.value !== id) return
    diffError.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === diffTurn && commissionId.value === id) diffLoading.value = false
  }
}

async function selectDiffFile(file: CommissionDiffFileSummary) {
  selectedDiffFile.value = file.path
  activeFileDiff.value = null
  fileDiffError.value = ''
  if (file.binary) return
  const id = commissionId.value
  if (!id) return
  const mine = ++fileDiffTurn
  fileDiffLoading.value = true
  try {
    const res = await getCommissionFileDiff(id, file.path)
    if (mine !== fileDiffTurn || commissionId.value !== id) return
    activeFileDiff.value = res
  } catch (failure) {
    if (mine !== fileDiffTurn || commissionId.value !== id) return
    fileDiffError.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === fileDiffTurn && commissionId.value === id) fileDiffLoading.value = false
  }
}

async function loadPlan() {
  const id = commissionId.value
  if (!id) return
  const mine = ++planTurn
  planLoading.value = true
  try {
    const res = await getCommissionPlan(id)
    if (mine !== planTurn || commissionId.value !== id) return
    planView.value = res
    planError.value = ''
  } catch (failure) {
    if (mine !== planTurn || commissionId.value !== id) return
    planError.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === planTurn && commissionId.value === id) planLoading.value = false
  }
}

async function loadArtifacts() {
  const id = commissionId.value
  if (!id) return
  const mine = ++artifactsTurn
  artifactsLoading.value = true
  try {
    const res = await getCommissionArtifacts(id)
    if (mine !== artifactsTurn || commissionId.value !== id) return
    artifactItems.value = Array.isArray(res.items) ? res.items : []
    brokenArtifacts.value = new Set()
    artifactsLoaded.value = true
    artifactsError.value = ''
  } catch (failure) {
    if (mine !== artifactsTurn || commissionId.value !== id) return
    artifactsError.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === artifactsTurn && commissionId.value === id) artifactsLoading.value = false
  }
}

function ensureActiveTabLoaded(force = false) {
  if (activeTab.value === 'trace' && (force || !traceLoaded.value)) {
    void loadEvents(false)
  } else if (activeTab.value === 'diff' && (force || !diffSummary.value)) {
    void loadDiff()
  } else if (activeTab.value === 'plan' && (force || !planView.value)) {
    void loadPlan()
  } else if (activeTab.value === 'artifacts' && (force || !artifactsLoaded.value)) {
    void loadArtifacts()
  }
}

const tabButtonRefs = new Map<CommissionDetailTab, HTMLButtonElement>()

function setTabButtonRef(tabName: CommissionDetailTab, el: HTMLButtonElement | null) {
  if (el) tabButtonRefs.set(tabName, el)
  else tabButtonRefs.delete(tabName)
}

function selectTab(tabName: CommissionDetailTab) {
  if (activeTab.value === tabName) return
  void router.replace({
    query: {
      ...route.query,
      tab: tabName === 'overview' ? undefined : tabName,
    },
  })
}

function handleTabKeydown(event: KeyboardEvent, currentTab: CommissionDetailTab) {
  const index = TABS.indexOf(currentTab)
  if (index < 0) return
  let nextIndex = -1
  if (event.key === 'ArrowRight') nextIndex = (index + 1) % TABS.length
  else if (event.key === 'ArrowLeft') nextIndex = (index - 1 + TABS.length) % TABS.length
  else if (event.key === 'Home') nextIndex = 0
  else if (event.key === 'End') nextIndex = TABS.length - 1
  if (nextIndex < 0) return
  event.preventDefault()
  const nextTab = TABS[nextIndex]
  selectTab(nextTab)
  void nextTick(() => {
    tabButtonRefs.get(nextTab)?.focus()
  })
}

function refreshAll() {
  void loadDetail()
  ensureActiveTabLoaded(true)
}

function goBack() {
  void router.push({ path: '/familiars/commissions' })
}

function openFamiliar() {
  if (!detail.value || !familiarSessionId.value) return
  void router.push({
    path: '/familiars/space',
    query: {
      project: detail.value.project || undefined,
      familiar: familiarSessionId.value,
    },
  })
}

async function act(name: string, work: () => Promise<unknown>, done = '', words = describeConsoleError) {
  const targetId = detail.value?.id || commissionId.value
  const mine = ++actionSeq
  const isCurrent = () => mine === actionSeq && commissionId.value === targetId
  busy.value = name
  note.value = ''
  let failed = ''
  try {
    await work()
    if (!isCurrent()) return false
    note.value = done
  } catch (failure) {
    if (!isCurrent()) return false
    failed = words(failure, t, te)
  }
  await loadDetail()
  if (!isCurrent()) return false
  if (failed) {
    error.value = failed
  }
  busy.value = ''
  return !failed
}

async function tell() {
  if (!detail.value) return
  const targetId = detail.value.id
  const text = sentence.value.trim()
  if (!text || busy.value) return
  const mine = draft
  const sent = await act('tell', () => tellCommission(targetId, text), t('power.space.familiars.sent'))
  if (sent && commissionId.value === targetId && draft === mine) sentence.value = ''
}

async function redirect() {
  if (!detail.value) return
  const targetId = detail.value.id
  const text = sentence.value.trim()
  if (!text || busy.value) return
  const mine = draft
  const sent = await act('redirect', () => redirectCommission(targetId, text), t('power.space.familiars.redirected'))
  if (sent && commissionId.value === targetId && draft === mine) sentence.value = ''
}

const describeSideAskError: typeof describeConsoleError = (failure, translate, exists) => {
  const markedErr = failure as { __ephemeralFailed?: boolean; detail?: string } | null
  if (markedErr && markedErr.__ephemeralFailed) {
    return markedErr.detail
      ? translate('power.space.familiars.sideAskFailedDetail', { detail: markedErr.detail })
      : translate('power.space.familiars.sideAskFailed')
  }
  return describeConsoleError(failure, translate, exists)
}

async function askSide() {
  if (!detail.value) return
  const targetId = detail.value.id
  const text = sentence.value.trim()
  if (!text || busy.value) return
  const mine = draft
  let replyText = ''
  const ok = await act('ephemeral', async () => {
    const res = await askEphemeralCommission(targetId, text)
    const errDetail = typeof res.error === 'string' ? res.error.trim() : ''
    const trimmed = String(res.answer ?? res.text ?? '').trim()
    if (errDetail || res.cancelled || !trimmed) {
      throw { __ephemeralFailed: true, detail: errDetail }
    }
    replyText = trimmed
  }, '', describeSideAskError)
  if (ok && replyText && commissionId.value === targetId) {
    sideAnswer.value = replyText
    if (draft === mine) sentence.value = ''
  }
}

async function answer(given: GivenAnswer) {
  if (!detail.value || !saysSomething(given) || busy.value) return
  const targetId = detail.value.id
  const targetTitle = detail.value.title
  const targetAsk = detail.value.ask ?? null
  let lost = ''
  answered.value = ''
  const took = await act(
    answeringAs(given),
    async () => { lost = await sendAnswer(targetId, given, targetAsk, t) },
    '',
    describeAnswerError,
  )
  if (took && lost && commissionId.value === targetId) answered.value = `${targetTitle}: ${lost}`
}

function stop() {
  if (!detail.value || busy.value) return
  const targetId = detail.value.id
  void act('stop', () => stopCommission(targetId), t('power.space.familiars.stopped'))
}

watch(commissionId, () => {
  actionSeq += 1
  busy.value = ''
  error.value = ''
  detail.value = null
  note.value = ''
  answered.value = ''
  sideAnswer.value = ''
  sentence.value = ''
  resetTabCaches()
  void loadDetail()
  ensureActiveTabLoaded(true)
})

watch(activeTab, () => {
  ensureActiveTabLoaded(false)
})

onMounted(() => {
  void loadDetail()
  ensureActiveTabLoaded(false)
})

onBeforeUnmount(() => {
  if (copyResetTimer) {
    clearTimeout(copyResetTimer)
    copyResetTimer = null
  }
})
</script>

<style scoped>
.commission-detail { max-width: 1200px; margin: 0 auto; padding: var(--nk-s-6); }
.top-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 14px; }
.grow { flex: 1; }
.block { margin-bottom: 12px; }
.pad { padding: 24px 4px; }
.muted { margin: 0; color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; }
.overview-reason { -webkit-user-select: text; user-select: text; }
.text { margin: 0 0 8px; line-height: 1.6; overflow-wrap: anywhere; }
.num { white-space: nowrap; font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; }
.detail-header { margin-bottom: 16px; padding: 14px 16px; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-card); background: var(--nk-card); box-shadow: var(--nk-card-shadow); }
.title-row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 10px; }
h1 { margin: 0; font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track); overflow-wrap: anywhere; }
h2 { margin: 0 0 8px; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.meta-grid { display: flex; flex-wrap: wrap; gap: 10px 24px; margin: 0; }
.meta-grid > div { display: flex; align-items: baseline; gap: 6px; font-size: var(--nk-fs-sm); }
.meta-grid dt { color: var(--nk-ink-2); }
.meta-grid dd { margin: 0; color: var(--nk-ink); -webkit-user-select: text; user-select: text; }
.level-badge { margin-left: 4px; padding: 0 6px; border-radius: var(--nk-r-pill); font-size: var(--nk-fs-xs); background: var(--nk-primary-soft); color: var(--nk-primary-ink); }
.state { display: inline-block; padding: 1px 10px; font-size: var(--nk-fs-xs); white-space: nowrap; border-radius: var(--nk-r-pill); color: var(--nk-ink-2); background: var(--nk-surface-sunken); }
.state--working { color: var(--nk-ok); background: var(--nk-ok-soft); }
.state--waiting_user { color: var(--nk-warn); background: var(--nk-warn-soft); font-weight: 500; }
.state--done, .state--completed { color: var(--nk-ok); background: var(--nk-ok-soft); }
.state--failed, .state--blocked { color: var(--nk-danger); background: var(--nk-danger-soft); }
.say { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.say .el-input { flex: 1; min-width: 180px; }
.say .el-button + .el-button { margin-left: 0; }
.side-answer { padding: 8px 12px; border: 1px solid var(--nk-card-edge); border-left: 3px solid var(--nk-primary); border-radius: var(--nk-r-ctl); background: var(--nk-card); }
.side-answer-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; }
.side-answer .text { -webkit-user-select: text; user-select: text; }
.side-close { display: inline-grid; place-items: center; width: 24px; height: 24px; padding: 0; border: 0; border-radius: 50%; background: none; cursor: pointer; color: var(--nk-ink-2); }
.side-close:hover { background: var(--nk-primary-soft); color: var(--nk-ink); }
.side-close__icon { width: 16px; height: 16px; }
.tab-bar { display: flex; flex-wrap: wrap; gap: 6px; border-bottom: 1px solid var(--nk-line); margin-bottom: 14px; }
.tab-btn { appearance: none; border: 0; border-bottom: 2px solid transparent; background: none; padding: 8px 14px; font: inherit; font-size: var(--nk-fs-sm); color: var(--nk-ink-2); cursor: pointer; display: inline-flex; align-items: center; gap: 6px; }
.tab-btn:hover { color: var(--nk-ink); }
.tab-btn.active { color: var(--nk-primary-ink); border-bottom-color: var(--nk-primary); font-weight: 500; }
.tab-badge { padding: 0 6px; border-radius: var(--nk-r-pill); font-size: var(--nk-fs-xs); font-family: var(--nk-font-num); background: var(--nk-surface-sunken); color: var(--nk-ink-2); }
.panel { padding: 16px; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-card); background: var(--nk-card); box-shadow: var(--nk-card-shadow); }
.panel[hidden] { display: none; }
.section { margin-bottom: 16px; }
.section:last-child { margin-bottom: 0; }
.section-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.section-actions { display: flex; gap: 6px; }
.mini-btn:has(> .mini-btn__icon) { display: inline-flex; align-items: center; gap: 4px; }
.mini-btn__icon { width: 12px; height: 12px; }
.mini-btn { font: inherit; font-size: var(--nk-fs-xs); padding: 2px 9px; border-radius: var(--nk-r-pill); border: 1px solid var(--nk-edge); background: var(--nk-surface-2); color: var(--nk-primary-ink-base); cursor: pointer; }
.mini-btn:hover { border-color: var(--nk-edge); background: var(--nk-secondary-hover-bg); filter: var(--nk-hover); box-shadow: var(--nk-hover-ring); }
.plain-block { margin: 0; padding: 10px 12px; border-radius: var(--nk-r-row); background: var(--nk-surface-sunken); font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); line-height: 1.55; letter-spacing: 0; white-space: pre-wrap; word-break: break-word; overflow-x: auto; }
.markdown-body { line-height: 1.65; overflow-wrap: anywhere; -webkit-user-select: text; user-select: text; }
.markdown-body :deep(pre) { padding: 10px 12px; border-radius: var(--nk-r-row); background: var(--nk-surface-sunken); overflow-x: auto; }
.markdown-body :deep(code) { font-family: var(--nk-font-mono); letter-spacing: 0; font-size: 0.9em; }
.file-chips { display: flex; flex-wrap: wrap; gap: 6px; margin: 0; padding: 0; list-style: none; }
.file-chip { padding: 2px 8px; border-radius: var(--nk-r-row); background: var(--nk-surface-sunken); font-family: var(--nk-font-mono); letter-spacing: 0; font-size: var(--nk-fs-xs); -webkit-user-select: text; user-select: text; }
.quick-links { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.trace-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
.trace-item { padding: 10px 12px; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-ctl); background: var(--nk-surface-2); }
.trace-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: var(--nk-fs-xs); }
.trace-seq { color: var(--nk-ink-2); }
.trace-kind { padding: 1px 7px; border-radius: var(--nk-r-row); background: var(--nk-surface-sunken); font-family: var(--nk-font-mono); letter-spacing: 0; font-size: var(--nk-fs-xs); }
.trace-summary { margin: 6px 0 0; font-size: var(--nk-fs-sm); line-height: 1.5; overflow-wrap: anywhere; -webkit-user-select: text; user-select: text; }
.trace-json { margin-top: 8px; max-height: 300px; overflow: auto; }
.load-more { margin-top: 12px; text-align: center; }
.empty-box { display: grid; gap: 10px; justify-items: start; }
.diff-layout { display: grid; grid-template-columns: minmax(210px, 280px) minmax(0, 1fr); gap: 12px; }
@media (max-width: 780px) { .diff-layout { grid-template-columns: 1fr; } }
.diff-files { display: flex; flex-direction: column; gap: 4px; max-height: 540px; overflow-y: auto; }
.diff-file-btn { display: flex; align-items: center; justify-content: space-between; gap: 8px; width: 100%; text-align: left; padding: 7px 10px; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-row); background: var(--nk-surface-2); color: var(--nk-ink-2); cursor: pointer; font-size: var(--nk-fs-xs); }
.diff-file-btn.active { border-color: var(--nk-primary); background: var(--nk-primary-soft); color: var(--nk-primary-ink); }
.diff-file-path { overflow-wrap: anywhere; font-family: var(--nk-font-mono); letter-spacing: 0; }
.diff-file-stats { display: inline-flex; gap: 4px; flex: none; font-family: var(--nk-font-num); font-size: var(--nk-fs-xs); }
.stat-add { color: var(--nk-ok); }
.stat-del { color: var(--nk-danger); }
.stat-bin { color: var(--nk-ink-2); }
.diff-viewer { min-width: 0; }
.diff-lines { border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-row); overflow: auto; max-height: 540px; font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); line-height: 1.5; letter-spacing: 0; -webkit-user-select: text; user-select: text; }
.diff-line { padding: 0 10px; white-space: pre; }
.diff-line.is-add { background: var(--nk-ok-soft); color: var(--nk-ink); }
.diff-line.is-del { background: var(--nk-danger-soft); color: var(--nk-ink); }
.diff-line.is-hunk { background: var(--nk-primary-soft); color: var(--nk-primary-ink); }
.diff-line.is-meta { color: var(--nk-ink-2); }
.artifact-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 12px; }
.artifact-card { border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-ctl); overflow: hidden; background: var(--nk-surface-2); display: flex; flex-direction: column; }
.artifact-preview { min-height: 140px; max-height: 260px; display: flex; align-items: center; justify-content: center; background: var(--nk-surface-sunken); overflow: hidden; }
.artifact-preview img { max-width: 100%; max-height: 260px; object-fit: contain; display: block; }
.artifact-missing { padding: 16px; text-align: center; }
.artifact-meta { padding: 10px 12px; display: grid; gap: 4px; }
.artifact-name { font-size: var(--nk-fs-sm); overflow-wrap: anywhere; -webkit-user-select: text; user-select: text; }
.artifact-caption { margin: 2px 0 0; font-size: var(--nk-fs-xs); color: var(--nk-ink-2); -webkit-user-select: text; user-select: text; }
</style>
