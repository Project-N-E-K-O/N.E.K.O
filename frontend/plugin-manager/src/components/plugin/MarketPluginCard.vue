<template>
  <el-card
    class="plugin-card market-plugin-card"
    :class="{ 'market-plugin-card--installed': effectiveAction.installed }"
    @click="$emit('click')"
  >
    <template #header>
      <div class="plugin-card-header">
        <div class="plugin-info">
          <el-tag v-if="plugin.is_recommended" size="small" type="warning" effect="plain" class="type-tag">
            {{ t('market.recommended') }}
          </el-tag>
          <h3 class="plugin-name">
            <button
              type="button"
              class="plugin-name__button"
              data-testid="plugin-details-button"
              @click.stop="$emit('click')"
            >{{ plugin.name }}</button>
          </h3>
          <el-tag v-if="awaitingReply > 0" size="small" type="warning" data-testid="market-awaiting-reply">
            {{ t('marketFeedback.awaitingReply') }} {{ awaitingReply }}
          </el-tag>
          <el-tag v-if="effectiveAction.installed" size="small" type="success">
            {{ effectiveAction.effectiveSource === 'builtin' ? t('market.usingBuiltin') : t('market.installed') }}
          </el-tag>
          <!-- v2 (R8): yanked 红色徽章；当前装的版本被作者撤回时显示 -->
          <el-tooltip
            v-if="yanked"
            :content="yankReason || t('market.yankedDefault')"
            placement="top"
          >
            <el-tag size="small" type="danger" class="yank-badge">
              {{ t('market.yanked') }}
            </el-tag>
          </el-tooltip>
        </div>
      </div>
    </template>

    <div class="plugin-card-body">
      <p class="plugin-description">
        {{ plugin.short_description || plugin.description || t('market.noDescription') }}
      </p>

      <div class="plugin-tags">
        <el-tag
          v-for="tag in plugin.tags?.slice(0, 4)"
          :key="tag"
          size="small"
          type="info"
          effect="plain"
          class="plugin-tag"
        >
          {{ tag }}
        </el-tag>
        <span v-if="plugin.tags && plugin.tags.length > 4" class="plugin-tags__more">
          +{{ plugin.tags.length - 4 }}
        </span>
      </div>

      <div class="plugin-meta">
        <el-tag v-if="plugin.version" size="small" type="info" class="plugin-version-tag">v{{ plugin.version }}</el-tag>
        <span class="plugin-author">
          <el-icon><User /></el-icon>
          {{ plugin.author?.name || t('market.unknownAuthor') }}
        </span>
        <span class="plugin-downloads">
          <el-icon><Download /></el-icon>
          {{ formatCount(plugin.downloads) }}
        </span>
      </div>

      <div class="plugin-card-actions">
        <!-- v2 (R9.1 / R9.8): 已装且本地版本 < market 最新 → 显示 upgrade 按钮（列表行主动作走 tonal） -->
        <el-button
          v-if="showUpgrade"
          type="primary"
          plain
          size="small"
          :loading="upgrading"
          :disabled="upgrading"
          @click.stop="$emit('upgrade')"
        >
          {{ upgrading ? t('market.upgrading') : t('market.upgradeTo', { version: plugin.version }) }}
        </el-button>
        <el-button
          v-else-if="effectiveAction.kind === 'blocked'"
          size="small"
          disabled
        >
          {{ t('market.autoUpgradeBlocked') }}
        </el-button>
        <el-button
          v-else-if="effectiveAction.kind === 'builtin'"
          size="small"
          disabled
        >
          {{ t('market.usingBuiltin') }}
        </el-button>
        <!-- Market 已装且无新版可升 → 显示禁用的"已安装"按钮 -->
        <el-button
          v-else-if="effectiveAction.kind === 'installed'"
          size="small"
          disabled
        >
          {{ t('market.installed') }}
        </el-button>
        <!-- 未装 + Market 没有发布版本 → 禁用安装，文案"暂无可用版本" -->
        <el-button
          v-else-if="effectiveAction.kind === 'unavailable'"
          size="small"
          disabled
        >
          {{ t('market.noVersionAvailable') }}
        </el-button>
        <!-- 未装且 Market 有发布版本 → 正常 install（列表行主动作走 tonal） -->
        <span
          v-else
          class="plugin-card-action-button"
          :class="{ 'plugin-card-action-button--disabled': installing }"
          @click.stop
        >
          <el-button
            type="primary"
            plain
            size="small"
            :loading="installing"
            :disabled="installing"
            @click.stop="$emit('install')"
          >
            {{ installing ? t('market.installing') : t('market.install') }}
          </el-button>
        </span>
      </div>
    </div>
  </el-card>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { User, Download } from '@element-plus/icons-vue'
import type { MarketPlugin } from '@/api/market'
import { compareVersion } from '@/utils/version'
import type { MarketPluginAction } from '@/utils/marketPluginInstallState'

interface Props {
  plugin: MarketPlugin
  awaitingReply?: number
  installed?: boolean
  installing?: boolean
  /** v2: 本地已装版本；用于和 plugin.version 比较是否需要升级。 */
  localVersion?: string
  /** v2: 当前装的版本被 Market 作者撤回。 */
  yanked?: boolean
  /** v2: yanked 工具提示文案。 */
  yankReason?: string
  /** v2: upgrading 状态（按钮 loading + disabled）。 */
  upgrading?: boolean
  /** Effective-source aware action returned by the Market installed projection. */
  action?: MarketPluginAction
}

const props = withDefaults(defineProps<Props>(), {
  awaitingReply: 0,
  installed: false,
  installing: false,
  localVersion: undefined,
  yanked: false,
  yankReason: '',
  upgrading: false,
  action: undefined,
})

defineEmits<{
  click: []
  install: []
  upgrade: []
}>()

const { t } = useI18n()

/**
 * v2 (R9.1 / R9.8): 升级按钮显示条件 —— 已装、本地有版本号、Market 有版本号、
 * 且 semver 比较显示本地落后。任一条件失败即不显示。
 */
const legacyShowUpgrade = computed(() => {
  if (!props.installed) return false
  if (!props.localVersion || !props.plugin.version) return false
  if (!props.plugin.has_release) return false
  return compareVersion(props.localVersion, props.plugin.version) < 0
})

const effectiveAction = computed<MarketPluginAction>(() => {
  if (props.action) return props.action
  if (legacyShowUpgrade.value) {
    return {
      kind: 'upgrade',
      effectiveSource: 'market',
      currentVersion: props.localVersion || '',
      targetVersion: props.plugin.version,
      installed: true,
    }
  }
  return {
    kind: props.installed ? 'installed' : props.plugin.has_release ? 'install' : 'unavailable',
    effectiveSource: props.installed ? 'market' : 'unknown',
    currentVersion: props.localVersion || '',
    targetVersion: props.plugin.version,
    installed: props.installed,
  }
})

const showUpgrade = computed(() =>
  effectiveAction.value.kind === 'upgrade' || effectiveAction.value.kind === 'override_builtin',
)

function formatCount(count: number): string {
  if (count >= 1000) return `${(count / 1000).toFixed(1)}k`
  return String(count || 0)
}
</script>

<style scoped>
.plugin-card {
  display: flex;
  flex-direction: column;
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

.plugin-card :deep(> .el-card__body) {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.plugin-card:hover {
  border-color: var(--nk-primary);
  filter: var(--nk-hover);
  box-shadow: var(--nk-hover-ring), 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.market-plugin-card--installed {
  /* v2: 已装态不再整体置灰 —— 升级按钮 / yanked 徽章需要清晰显示 */
  opacity: 1;
}

.plugin-card-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  min-height: 72px;
}

.plugin-info {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
  flex: 1 1 auto;
}

.plugin-name {
  margin: 0;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
  word-break: break-word;
}

.plugin-name__button {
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

.plugin-name__button:focus-visible,
.plugin-card-actions :deep(.el-button:focus-visible) {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 3px;
}

.plugin-card:focus-within {
  border-color: var(--nk-primary);
}

.plugin-card-body {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.plugin-description {
  margin: 0;
  min-height: 3em;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.plugin-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-1);
  margin-top: 10px;
  min-height: 20px;
}

.plugin-tag {
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.plugin-tags__more {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink-2);
}

.plugin-meta {
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
  margin-top: auto;
  padding-top: 10px;
  flex-wrap: wrap;
}

.plugin-version-tag {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

.plugin-author,
.plugin-downloads {
  display: flex;
  align-items: center;
  gap: 3px;
}

.plugin-downloads {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
}

.plugin-card-actions {
  display: flex;
  justify-content: flex-end;
  padding-top: var(--nk-s-3);
  margin-top: 0;
}

.plugin-card-action-button--disabled {
  cursor: not-allowed;
}

.plugin-card-action-button--disabled :deep(.el-button) {
  cursor: not-allowed;
}

.type-tag {
  flex-shrink: 0;
}

@media (prefers-reduced-motion: reduce) {
  .plugin-card {
    transition: none;
  }
}
</style>
