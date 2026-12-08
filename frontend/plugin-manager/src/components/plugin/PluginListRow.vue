<template>
  <el-card
    class="plugin-list-row-card"
    :class="{ 'plugin-list-row-card--selected': isSelected }"
    @click="$emit('click')"
    @contextmenu.prevent="$emit('contextmenu', $event)"
  >
    <div class="plugin-list-row-card__content">
      <div class="plugin-list-row-card__main">
        <div class="plugin-list-row-card__headline">
          <div class="plugin-list-row-card__heading-main">
            <h3 class="plugin-list-row-card__name">
              <button
                type="button"
                class="plugin-list-row-card__name-button"
                data-testid="plugin-details-button"
                @click.stop="$emit('click')"
              >{{ displayText.name }}</button>
            </h3>
            <StatusIndicator :status="plugin.status || 'stopped'" />
            <span
              v-if="isPartlyUnconfirmed(plugin.consent)"
              class="plugin-list-row-card__partial-note"
              :title="t('pluginConsent.findings.partialTagHint')"
              data-testid="plugin-blind-spots"
            >{{ t('pluginConsent.findings.partialTag') }}</span>
          </div>
          <el-button
            v-if="availableUiAction"
            data-testid="plugin-open-ui"
            class="plugin-list-row-card__ui-action"
            size="small"
            type="primary"
            plain
            @click.stop="$emit('open-ui', availableUiAction)"
          >
            <span>{{ t('plugins.ui.open') }}</span>
            <ArrowRight class="plugin-list-row-card__ui-arrow" aria-hidden="true" />
          </el-button>
        </div>

        <p class="plugin-list-row-card__description">
          {{ displayText.description || t('common.noData') }}
        </p>

        <PluginMetricsInline
          v-if="showMetrics"
          :plugin-id="plugin.id"
          :plugin-status="plugin.status || 'stopped'"
        />

        <SourceDetailRow
          v-if="showSourceDetail"
          :install-source="plugin.install_source"
          :latest-version="latestVersion"
        />

        <div class="plugin-list-row-card__meta-line">
          <span class="plugin-list-row-card__type">{{ typeLabel }}</span>
          <span class="plugin-list-row-card__sep" aria-hidden="true">·</span>
          <span class="plugin-list-row-card__mono" :title="`v${plugin.version}`">v{{ plugin.version }}</span>
          <span v-if="hasVisibleSource" class="plugin-list-row-card__sep" aria-hidden="true">·</span>
          <SourceTag
            :source="plugin.install_source?.source"
            :registry-source="plugin.source"
            :has-update="hasUpdate"
            compact
          />
          <span v-if="plugin.autoStart === true" class="plugin-list-row-card__sep" aria-hidden="true">·</span>
          <PluginAutoStartBadge v-if="plugin.autoStart === true" />
          <span class="plugin-list-row-card__sep" aria-hidden="true">·</span>
          <span class="plugin-list-row-card__mono plugin-list-row-card__id">{{ plugin.id }}</span>
        </div>
      </div>
    </div>
  </el-card>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowRight } from '@element-plus/icons-vue'
import StatusIndicator from '@/components/common/StatusIndicator.vue'
import PluginAutoStartBadge from './PluginAutoStartBadge.vue'
import PluginMetricsInline from '@/components/plugin/PluginMetricsInline.vue'
import SourceTag from '@/components/plugin/SourceTag.vue'
import SourceDetailRow from '@/components/plugin/SourceDetailRow.vue'
import { useMarketVersionsStore } from '@/stores/marketVersions'
import { hasNewerVersion } from '@/utils/version'
import { resolvePluginDisplayText } from '@/utils/pluginDisplay'
import { isOpenUiNavigationAction } from '@/utils/pluginListActions'
import { isPartlyUnconfirmed } from '@/utils/pluginCapabilities'
import type { PluginListAction, PluginMeta, PluginInstallSourceDetailMarket } from '@/types/api'

interface Props {
  plugin: PluginMeta & { status?: string; enabled?: boolean; autoStart?: boolean; type?: string }
  isSelected?: boolean
  showMetrics?: boolean
  showSourceDetail?: boolean
  enableUiAction?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  isSelected: false,
  showMetrics: false,
  showSourceDetail: false,
  enableUiAction: false,
})

defineEmits<{
  click: []
  contextmenu: [event: MouseEvent]
  'open-ui': [action: PluginListAction]
}>()

const { t, locale } = useI18n()
const marketVersions = useMarketVersionsStore()

const displayText = computed(() => resolvePluginDisplayText(props.plugin, locale.value))
const availableUiAction = computed(() => {
  if (!props.enableUiAction) return null
  return props.plugin.list_actions?.find((action) => {
    if (!isOpenUiNavigationAction(action) || action.disabled) return false
    return !action.requires_running || props.plugin.status === 'running'
  }) || null
})

const latestVersion = computed<string | null>(() => {
  const src = props.plugin.install_source
  if (!src || src.source !== 'market') return null
  const detail = src.source_detail as PluginInstallSourceDetailMarket | null
  if (!detail?.plugin_market_id) return null
  return marketVersions.latest(detail.plugin_market_id, detail.channel)
})

const hasVisibleSource = computed<boolean>(() => {
  const source = props.plugin.source === 'project' ? 'project' : props.plugin.install_source?.source
  return Boolean(source && source !== 'unknown')
})

const hasUpdate = computed<boolean>(() => {
  const src = props.plugin.install_source
  if (!src || src.source !== 'market') return false
  const detail = src.source_detail as PluginInstallSourceDetailMarket | null
  return hasNewerVersion(detail?.version, latestVersion.value)
})

const typeLabel = computed(() => {
  if (props.plugin.type === 'adapter') return t('plugins.typeAdapter')
  return t('plugins.typePlugin')
})
</script>

<style scoped>
.plugin-list-row-card {
  cursor: pointer;
  border-radius: var(--plugin-entry-radius, var(--nk-r-card));
  background: var(--nk-card);
  border-color: var(--nk-card-edge);
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
  transition:
    box-shadow var(--nk-t-base) var(--nk-ease),
    border-color var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease);
}

.plugin-list-row-card:hover {
  border-color: var(--nk-primary);
  filter: var(--nk-hover);
  box-shadow: var(--nk-hover-ring), 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.plugin-list-row-card--selected,
.plugin-list-row-card--selected:hover {
  border-color: var(--nk-primary);
  box-shadow: 0 0 0 4px var(--nk-primary-soft), var(--nk-lit-glow);
}

.plugin-list-row-card__content {
  display: block;
  min-width: 0;
}

.plugin-list-row-card__main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.plugin-list-row-card__headline {
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
}

.plugin-list-row-card__heading-main {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
  flex: 1 1 auto;
}

.plugin-list-row-card__name {
  margin: 0;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
  word-break: break-word;
}

.plugin-list-row-card__partial-note {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.plugin-list-row-card__partial-note::before {
  content: "·";
  margin-right: 6px;
  color: var(--nk-ink-3);
}

.plugin-list-row-card__description {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.plugin-list-row-card__name-button {
  display: block;
  max-width: 100%;
  padding: 0;
  border: 0;
  border-radius: var(--nk-r-mark);
  background: transparent;
  color: inherit;
  font: inherit;
  letter-spacing: inherit;
  line-height: inherit;
  text-align: left;
  cursor: pointer;
}

.plugin-list-row-card__name-button:focus-visible,
.plugin-list-row-card__ui-action:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 3px;
}

.plugin-list-row-card:focus-within {
  border-color: var(--nk-primary);
}

.plugin-list-row-card__ui-action {
  flex-shrink: 0;
  margin-left: auto;
}

.plugin-list-row-card__ui-action :deep(> span) {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.plugin-list-row-card__ui-arrow {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
}

/* 去胶囊化纯排版底栏：类型 · 版本 · 来源 · 自动启动 · ID，彻底消除套娃灰盒。 */
.plugin-list-row-card__meta-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px 6px;
  min-width: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.plugin-list-row-card__sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.plugin-list-row-card__mono {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.plugin-list-row-card__id {
  overflow-wrap: anywhere;
}

.plugin-list-row-card__meta-line :deep(.source-tag-group) {
  gap: 2px 6px;
}

.plugin-list-row-card__meta-line :deep(.source-tag) {
  display: inline-flex;
  align-items: center;
  height: auto;
  min-height: 0;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  overflow: visible;
}

.plugin-list-row-card__meta-line :deep(.source-tag--channel .source-tag__icon) {
  display: none;
}

.plugin-list-row-card__meta-line :deep(.source-tag--update) {
  color: var(--nk-primary-ink);
  font-weight: 500;
}

.plugin-list-row-card__meta-line :deep(.source-tag--update::before) {
  content: "·";
  margin-right: 6px;
  color: var(--nk-ink-3);
  font-weight: 400;
}

.plugin-list-row-card__meta-line :deep(.source-tag--update .source-tag__icon) {
  margin-right: 2px;
  font-size: 12px;
}

.plugin-list-row-card__meta-line :deep(.plugin-start-mode) {
  display: inline-flex;
  align-items: center;
  gap: 0;
  min-height: 0;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.plugin-list-row-card__meta-line :deep(.plugin-start-mode__icon) {
  display: none;
}

@media (max-width: 640px) {
  .plugin-list-row-card__headline {
    align-items: flex-start;
  }
}

@media (prefers-reduced-motion: reduce) {
  .plugin-list-row-card {
    transition: none;
  }
}
</style>
