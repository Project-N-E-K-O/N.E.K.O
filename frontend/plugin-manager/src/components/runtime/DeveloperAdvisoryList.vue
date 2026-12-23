<template>
  <section
    v-if="!compact || advisories.length > 0 || loading || loadFailed"
    class="dev-adv"
    :class="{ 'dev-adv--compact nk-card': compact }"
    data-testid="developer-advisory-list"
  >
    <header v-if="compact" class="dev-adv__head">
      <div>
        <h3 class="dev-adv__title"><span class="nk-capbox">{{ w('dev.forgeTitle') }}</span></h3>
        <p class="dev-adv__sub">{{ w('dev.forgeSubtitle') }}</p>
      </div>
      <button
        type="button"
        class="dev-adv__link"
        data-testid="forge-open-runtime-panel"
        @click="openRuntimePanel"
      >{{ w('dev.openRuntimePanel') }}</button>
    </header>

    <p v-if="loading && advisories.length === 0" class="dev-adv__empty">{{ w('loading') }}</p>
    <div v-else-if="loadFailed && advisories.length === 0" class="dev-adv__error" data-testid="dev-advisories-error">
      <span>{{ w('loadFailed') }}</span>
      <el-button size="small" data-testid="dev-advisories-retry" @click="loadSelf">{{ w('retry') }}</el-button>
    </div>
    <p v-else-if="advisories.length === 0" class="dev-adv__empty" data-testid="dev-advisories-empty">
      {{ w('dev.emptyAdvisories') }}
    </p>
    <template v-else>
      <div v-if="loadFailed" class="dev-adv__error" data-testid="dev-advisories-error">
        <span>{{ w('loadFailed') }}</span>
        <el-button size="small" data-testid="dev-advisories-retry" @click="loadSelf">{{ w('retry') }}</el-button>
      </div>
      <ul class="dev-adv__list">
      <li
        v-for="item in advisories"
        :key="item.id"
        class="dev-adv__item"
        :class="{ 'dev-adv__item--dismissed': item.dismissed }"
        :data-advisory-code="item.code"
        data-testid="dev-advisory-item"
      >
        <div class="dev-adv__row">
          <i
            class="dev-adv__dot"
            :class="`dev-adv__dot--${item.severity}`"
            aria-hidden="true"
          />
          <div class="dev-adv__main">
            <p class="dev-adv__item-title">{{ ruleText(item, 'title') }}</p>
            <p class="dev-adv__item-desc">{{ ruleText(item, 'desc') }}</p>

            <ul v-if="findingsOf(item).length > 0" class="dev-adv__findings">
              <li
                v-for="(finding, idx) in findingsOf(item)"
                :key="`${item.id}-f-${idx}`"
                class="dev-adv__finding"
              >
                <code class="dev-adv__mono">{{ formatFinding(finding) }}</code>
              </li>
            </ul>

            <pre v-if="snippetOf(item)" class="dev-adv__snippet"><code>{{ snippetOf(item) }}</code></pre>
          </div>

          <div class="dev-adv__actions">
            <el-button
              v-for="action in item.actions"
              :key="action.action_id"
              size="small"
              :disabled="busyId === item.id"
              :data-action="action.action_id"
              @click="runAction(item, action)"
            >{{ actionLabel(action.action_id) }}</el-button>
            <el-button
              v-if="!compact && item.dismissible && !item.dismissed"
              size="small"
              text
              :disabled="busyId === item.id"
              data-testid="dev-advisory-dismiss"
              @click="emit('dismiss', item.id)"
            >{{ w('advisory.dismiss') }}</el-button>
            <el-button
              v-else-if="!compact && item.dismissed"
              size="small"
              text
              :disabled="busyId === item.id"
              data-testid="dev-advisory-restore"
              @click="emit('restore', item.id)"
            >{{ w('advisory.restore') }}</el-button>
          </div>
        </div>
      </li>
      </ul>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  getRuntimeAdvisories,
  type AdvisoryAction,
  type EligibilityFinding,
  type RuntimeAdvisory,
} from '@/api/runtimeScheduler'
import { useRuntimeSchedulerWords } from '@/i18n/runtime-scheduler/words'

const props = withDefaults(defineProps<{
  /** When supplied, renders external list without fetching (used by RuntimeScheduler). */
  items?: readonly RuntimeAdvisory[] | null
  /** Filter advisories to one plugin (used when mounted inside /plugins/_forge). */
  pluginId?: string | null
  /** Compact card mode for embedding inside /plugins/_forge project details. */
  compact?: boolean
  busyId?: string | null
}>(), {
  items: null,
  pluginId: null,
  compact: false,
  busyId: null,
})

const emit = defineEmits<{
  dismiss: [advisoryId: string]
  restore: [advisoryId: string]
}>()

const router = useRouter()
const { w } = useRuntimeSchedulerWords()
const fetched = ref<RuntimeAdvisory[]>([])
const fetchedPluginId = ref<string | null>(null)
const loading = ref(false)
const loadFailed = ref(false)
let fetchSeq = 0

const advisories = computed<readonly RuntimeAdvisory[]>(() => {
  if (props.items !== null) return props.items
  return fetched.value
})

async function loadSelf() {
  if (props.items !== null) return
  const pid = (props.pluginId || '').trim()
  if (!pid) {
    fetched.value = []
    fetchedPluginId.value = null
    loadFailed.value = false
    return
  }
  if (pid !== fetchedPluginId.value) {
    fetched.value = []
    loadFailed.value = false
    fetchedPluginId.value = pid
  }
  const seq = ++fetchSeq
  loading.value = true
  try {
    const res = await getRuntimeAdvisories({
      audience: 'developer',
      plugin_id: pid,
      include_dismissed: false,
    })
    if (seq === fetchSeq) {
      fetched.value = Array.isArray(res?.advisories) ? res.advisories : []
      loadFailed.value = false
    }
  } catch {
    if (seq === fetchSeq) loadFailed.value = true
  } finally {
    if (seq === fetchSeq) loading.value = false
  }
}

onMounted(() => {
  if (props.items === null) void loadSelf()
})

watch(
  () => [props.items, props.pluginId] as const,
  ([nextItems]) => {
    if (nextItems === null) void loadSelf()
  },
)

function ruleText(item: RuntimeAdvisory, field: 'title' | 'desc'): string {
  const key = `advisory.rules.${item.code}.${field}`
  const rendered = w(key, item.params || {})
  return rendered === key ? item.code : rendered
}

function actionLabel(actionId: string): string {
  const key = `advisory.actions.${actionId}`
  const rendered = w(key)
  return rendered === key ? actionId : rendered
}

function findingsOf(item: RuntimeAdvisory): EligibilityFinding[] {
  const raw = item.evidence?.findings
  if (!Array.isArray(raw)) return []
  return raw.filter((entry): entry is EligibilityFinding => !!entry && typeof entry === 'object').slice(0, 5)
}

function formatFinding(finding: EligibilityFinding): string {
  const file = finding.file || ''
  const line = finding.line ? `:${finding.line}` : ''
  const sym = finding.symbol || finding.detail || finding.code || ''
  if (file && sym) return `${file}${line} · ${sym}`
  return file || sym
}

function snippetOf(item: RuntimeAdvisory): string {
  const toml = item.evidence?.toml_snippet
  if (typeof toml === 'string' && toml.trim()) return toml
  const py = item.evidence?.python_snippet
  if (typeof py === 'string' && py.trim()) return py
  return ''
}

async function copyText(text: string) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const area = document.createElement('textarea')
      area.value = text
      area.style.position = 'fixed'
      area.style.opacity = '0'
      document.body.appendChild(area)
      let copied = false
      try {
        area.select()
        copied = document.execCommand('copy')
      } finally {
        area.remove()
      }
      if (!copied) {
        ElMessage.error(w('dev.copyFailed'))
        return
      }
    }
    ElMessage.success(w('dev.copied'))
  } catch {
    ElMessage.error(w('dev.copyFailed'))
  }
}

function openRuntimePanel() {
  void router.push({
    path: '/plugins/_runtime',
    query: props.pluginId ? { view: 'developer', plugin: props.pluginId } : { view: 'developer' },
  })
}

function runAction(_item: RuntimeAdvisory, action: AdvisoryAction) {
  if (action.kind === 'copy') {
    const text = typeof action.payload?.text === 'string' ? action.payload.text : ''
    if (text) void copyText(text)
    return
  }
  if (action.kind === 'navigate') {
    const path = typeof action.payload?.path === 'string' ? action.payload.path : ''
    if (path) void router.push(path)
  }
}
</script>

<style scoped>
.dev-adv {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
}
.dev-adv--compact {
  padding: var(--nk-s-5) var(--nk-s-6);
}
.dev-adv__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--nk-s-4);
  flex-wrap: wrap;
}
.dev-adv__title {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
}
.dev-adv__sub {
  margin: 4px 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}
.dev-adv__link {
  background: transparent;
  border: 0;
  padding: 0;
  cursor: pointer;
  color: var(--nk-primary-ink);
  font: var(--nk-type-note);
  font-weight: 500;
  letter-spacing: var(--nk-type-note-track);
  text-decoration: underline;
  text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent);
  text-underline-offset: 4px;
  white-space: nowrap;
}
.dev-adv__link:hover {
  text-decoration-color: currentColor;
}
.dev-adv__empty {
  margin: 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}
.dev-adv__error {
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}
.dev-adv__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
}
.dev-adv__item {
  padding: var(--nk-s-4) 0;
}
.dev-adv__item + .dev-adv__item {
  border-top: 1px solid var(--nk-line);
}
.dev-adv__item--dismissed {
  opacity: 0.62;
}
.dev-adv__row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: var(--nk-s-3);
  align-items: start;
}
.dev-adv__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  margin-top: 7px;
  background: var(--nk-primary);
}
.dev-adv__dot--warn {
  background: var(--nk-warn);
}
.dev-adv__dot--action {
  background: var(--nk-primary);
}
.dev-adv__dot--info {
  background: var(--nk-dot-ok);
}
.dev-adv__main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.dev-adv__item-title {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
}
.dev-adv__item-desc {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}
.dev-adv__findings {
  list-style: none;
  margin: 4px 0 0;
  padding: 0 0 0 var(--nk-s-3);
  border-left: 2px solid var(--nk-line);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.dev-adv__finding {
  color: var(--nk-ink-2);
  font-size: 12px;
}
.dev-adv__mono {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
  word-break: break-all;
}
.dev-adv__snippet {
  margin: 6px 0 0;
  padding: var(--nk-s-3) var(--nk-s-4);
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink);
  font-family: var(--nk-font-mono);
  font-size: 12px;
  line-height: 1.5;
  letter-spacing: 0;
  overflow-x: auto;
}
.dev-adv__actions {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-wrap: wrap;
  justify-content: flex-end;
}
@media (max-width: 720px) {
  .dev-adv__row {
    grid-template-columns: auto minmax(0, 1fr);
  }
  .dev-adv__actions {
    grid-column: 2;
    justify-content: flex-start;
  }
}
</style>
