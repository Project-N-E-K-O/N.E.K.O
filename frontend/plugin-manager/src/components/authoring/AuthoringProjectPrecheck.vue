<template>
  <div class="authoring-precheck">
    <el-alert v-if="requestError" :title="requestError" type="error" :closable="false" show-icon />
    <el-alert
      v-else-if="report"
      :title="t(report.passed ? 'authoring.precheckPassed' : 'authoring.precheckFailed')"
      :type="report.passed ? 'success' : 'error'"
      :closable="false"
      show-icon
    />
    <div class="authoring-precheck-actions">
      <el-button type="primary" :icon="MediaPlayIcon" :loading="running" :disabled="environmentBlocked" @click="run">
        {{ t(running ? 'authoring.precheckRunning' : 'authoring.precheckRun') }}
      </el-button>
      <el-button @click="emit('dependencies')">{{
        t('pythonPackages.openDependencies')
      }}</el-button>
      <span class="authoring-muted authoring-small">
        {{ t('authoring.precheckCiNote') }}
      </span>
    </div>
    <p v-if="environmentBlocked" class="authoring-muted authoring-small authoring-precheck__note">
      {{
        t(environment === 'unavailable' ? 'authoring.toolEnvironmentUnavailable' : 'authoring.toolEnvironmentNotReady')
      }}
    </p>
    <section v-if="report" class="authoring-precheck-env">
      <h4>{{ t('authoring.precheckEnv') }}</h4>
      <ul v-if="report.environment_issues.length" class="authoring-precheck-env__list">
        <li
          v-for="([severity, message], index) in report.environment_issues"
          :key="index"
          class="authoring-precheck-env__item"
        >
          <span
            class="authoring-precheck-severity"
            :class="`authoring-precheck-severity--${severity === 'error' ? 'error' : 'warning'}`"
          >
            <span class="authoring-precheck-dot" aria-hidden="true" />
            <span>{{
              t(
                severity === 'error'
                  ? 'authoring.precheckSeverityError'
                  : 'authoring.precheckSeverityWarning'
              )
            }}</span>
          </span>
          <span class="authoring-precheck-env__msg">{{ message }}</span>
        </li>
      </ul>
      <p v-else class="authoring-muted authoring-small authoring-precheck__note">
        {{ t('authoring.precheckEnvClean') }}
      </p>
    </section>
    <div v-if="stages.length" class="authoring-precheck-stages">
      <details
        v-for="stage in stages"
        :key="stage.name"
        class="authoring-precheck-stage"
        :open="stage.state === 'failed'"
      >
        <summary class="authoring-precheck-stage__summary">
          <NekoIcon :icon="iconChevDown" class="fold-chev" />
          <span class="authoring-precheck-stage__title">{{ t(stageTitleKey(stage.name)) }}</span>
          <span
            class="authoring-precheck-stage__state"
            :class="`authoring-precheck-stage__state--${stage.state}`"
          >
            <span class="authoring-precheck-dot" aria-hidden="true" />
            <span>{{ stageLabel(stage) }}</span>
          </span>
        </summary>
        <pre v-if="stage.output" class="authoring-precheck-stage__output">{{ stage.output }}</pre>
      </details>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevDown, iconMediaPlay } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useLocalizedError } from '@/composables/useLocalizedError'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import {
  precheckPluginProject,
  type PrecheckReport,
  type PrecheckStage,
  type Toolchain,
} from '@/api/pluginProjects'
import { useProjectErrorMessage } from '@/composables/useAuthoringProjects'
import { toolEnvironmentReady } from '@/components/authoring/toolEnvironment'
const MediaPlayIcon = nekoElIcon(iconMediaPlay)

type StageName = PrecheckStage['name']
type StageState = 'passed' | 'failed' | 'skipped'

const STAGE_ORDER: StageName[] = ['lint', 'sync', 'release-check']

const props = defineProps<{
  projectId: string
  environment?: Toolchain['tool_environment']
  dependencyRevision?: number
}>()
const emit = defineEmits<{ dependencies: [] }>()
const { t } = useI18n()
const describeError = useProjectErrorMessage()
const running = ref(false)
const report = ref<PrecheckReport | null>(null)
const requestFailure = useLocalizedError(describeError, 'precheckFailedToRun')
const requestError = requestFailure.message
watch(
  () => props.dependencyRevision,
  () => {
    report.value = null
    requestFailure.clear()
  }
)
// Unknown until the toolchain is read: the server refuses with a clear 503 then.
const environmentBlocked = computed(() => !!props.environment && !toolEnvironmentReady(props.environment))

interface StageView {
  name: StageName
  state: StageState
  output: string
}

const stages = computed<StageView[]>(() => {
  if (!report.value) return []
  const found = new Map(report.value.stages.map((stage) => [stage.name, stage]))
  let blocked = false
  return STAGE_ORDER.map((name) => {
    const stage = found.get(name)
    if (!stage) {
      // The CLI short-circuits after the first failing gate.
      const state: StageState = blocked ? 'skipped' : 'passed'
      return { name, state, output: '' }
    }
    blocked = blocked || !stage.passed
    return { name, state: (stage.passed ? 'passed' : 'failed') as StageState, output: stage.output }
  })
})

function stageTitleKey(name: StageName) {
  return name === 'lint'
    ? 'authoring.precheckStageLint'
    : name === 'sync'
      ? 'authoring.precheckStageSync'
      : 'authoring.precheckStageReleaseCheck'
}

function stageLabel(stage: StageView) {
  if (stage.state === 'passed') return t('authoring.precheckStagePassed')
  return stage.state === 'failed'
    ? t('authoring.precheckStageFailed')
    : t('authoring.precheckSkipped')
}

async function run() {
  if (running.value) return
  running.value = true
  const projectId = props.projectId
  const dependencyRevision = props.dependencyRevision
  const current = () =>
    props.projectId === projectId && props.dependencyRevision === dependencyRevision
  requestFailure.clear()
  try {
    const next = await precheckPluginProject(projectId)
    if (current()) report.value = next
  } catch (error) {
    if (current()) {
      report.value = null
      requestFailure.set(error)
    }
  } finally {
    running.value = false
  }
}
</script>

<style scoped>
.authoring-precheck {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
}

.authoring-precheck__note {
  margin: 0;
}

.authoring-precheck-env {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.authoring-precheck-env h4 {
  margin: 0;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.authoring-precheck-env__list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.authoring-precheck-env__item {
  display: flex;
  align-items: baseline;
  gap: var(--nk-s-2);
  font: var(--nk-type-body);
  color: var(--nk-ink);
}

.authoring-precheck-severity,
.authoring-precheck-stage__state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
  white-space: nowrap;
  font: 500 var(--nk-fs-xs) / 1.4 var(--nk-font);
  letter-spacing: var(--nk-type-note-track);
}

.authoring-precheck-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: currentColor;
}

.authoring-precheck-severity--error,
.authoring-precheck-stage__state--failed {
  color: var(--nk-danger);
}

.authoring-precheck-severity--warning {
  color: var(--nk-warn);
}

.authoring-precheck-stage__state--passed {
  color: var(--nk-ok);
}

.authoring-precheck-stage__state--skipped {
  color: var(--nk-ink-3);
}

.authoring-precheck-env__msg {
  min-width: 0;
  overflow-wrap: anywhere;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink-2);
}

/* Unified hairline-grouped disclosure list (zero nested cards) */
.authoring-precheck-stages {
  border-top: 1px solid var(--nk-line);
  border-bottom: 1px solid var(--nk-line);
}

.authoring-precheck-stage {
  border-top: 1px solid var(--nk-line);
}

.authoring-precheck-stage:first-child {
  border-top: 0;
}

.authoring-precheck-stage__summary {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: 10px 0;
  cursor: pointer;
  list-style: none;
  color: var(--nk-ink);
  transition: color var(--nk-t-fast) var(--nk-ease);
}

.authoring-precheck-stage__summary::-webkit-details-marker {
  display: none;
}

/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.authoring-precheck-stage__summary > .fold-chev {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  color: var(--nk-ink-3);
  transform: rotate(-90deg);
  transition: transform var(--nk-t-fast) var(--nk-ease), color var(--nk-t-fast) var(--nk-ease);
}

.authoring-precheck-stage[open] > .authoring-precheck-stage__summary > .fold-chev {
  transform: none;
  color: var(--nk-primary-ink);
}

.authoring-precheck-stage__summary:hover {
  color: var(--nk-primary-ink);
}

.authoring-precheck-stage__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
  border-radius: var(--nk-r-ctl);
}

.authoring-precheck-stage__title {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: inherit;
}

.authoring-precheck-stage__state {
  margin-left: auto;
}

.authoring-precheck-stage__output {
  margin: 0 0 var(--nk-s-3);
  max-height: 280px;
  overflow: auto;
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 1px solid var(--nk-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font: 400 var(--nk-fs-xs) / 1.7 var(--nk-font-mono);
  letter-spacing: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

@media (prefers-reduced-motion: reduce) {
  .authoring-precheck-stage__summary,
  .authoring-precheck-stage__summary > .fold-chev {
    transition: none;
  }
}
</style>
