<template>
  <el-card class="result-card">
    <template #header>
      <div class="card-header">
        <span>本地包</span>
        <div class="package-header-actions">
          <el-radio-group
            :model-value="packageFilterType"
            size="small"
            class="wb-segmented"
            @update:model-value="$emit('update:packageFilterType', $event)"
          >
            <el-radio-button label="all">全部</el-radio-button>
            <el-radio-button label="plugin">插件包</el-radio-button>
            <el-radio-button label="bundle">整合包</el-radio-button>
          </el-radio-group>
          <el-tag size="small" type="info">{{ totalCount }}</el-tag>
          <el-button size="small" :loading="loading" @click="$emit('refresh')">刷新</el-button>
        </div>
      </div>
    </template>

    <div v-if="targetDir" class="package-list-meta">
      <span class="package-list-meta__label">目录</span>
      <span class="package-list-meta__value">{{ targetDir }}</span>
    </div>

    <el-empty v-if="!loading && packages.length === 0" description="没有匹配的本地包" />

    <div v-else class="package-list">
      <TransitionGroup name="pkg-item" tag="div" class="package-list__inner">
        <div
          v-for="(pkg, index) in packages"
          :key="pkg.path"
          role="button"
          tabindex="0"
          class="package-list-item"
          :class="{ 'package-list-item--active': activePackage === pkg.path || activePackage === pkg.name }"
          :style="{ '--item-i': index }"
          @click="$emit('select', pkg)"
          @keydown.enter.prevent="$emit('select', pkg)"
          @keydown.space.prevent="$emit('select', pkg)"
        >
        <div class="package-list-item__main">
          <div class="package-list-item__title">
            <div class="package-list-item__name">{{ pkg.name }}</div>
            <el-tag size="small" effect="plain" :type="packageTagType(pkg)">
              {{ packageLabel(pkg) }}
            </el-tag>
          </div>
          <div class="package-list-item__meta">
            <span>{{ formatSize(pkg.size_bytes) }}</span>
            <span>{{ formatTime(pkg.modified_at) }}</span>
          </div>
        </div>

        <div class="package-list-item__actions">
          <el-button size="small" @click.stop="$emit('inspect', pkg)">检查</el-button>
          <el-button size="small" @click.stop="$emit('verify', pkg)">校验</el-button>
          <el-button size="small" type="primary" plain @click.stop="$emit('prepareInstall', pkg)">安装</el-button>
        </div>
      </div>
      </TransitionGroup>
    </div>
  </el-card>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { PluginCliLocalPackageItem } from '@/api/pluginCli'

const { locale } = useI18n()

defineProps<{
  loading: boolean
  totalCount: number
  targetDir: string
  activePackage: string
  packageFilterType: 'all' | 'plugin' | 'bundle'
  packages: PluginCliLocalPackageItem[]
}>()

defineEmits<{
  refresh: []
  select: [pkg: PluginCliLocalPackageItem]
  inspect: [pkg: PluginCliLocalPackageItem]
  verify: [pkg: PluginCliLocalPackageItem]
  prepareInstall: [pkg: PluginCliLocalPackageItem]
  'update:packageFilterType': [value: 'all' | 'plugin' | 'bundle']
}>()

function inferPackageType(pkg: PluginCliLocalPackageItem): 'plugin' | 'bundle' {
  return pkg.name.toLowerCase().endsWith('.neko-bundle') ? 'bundle' : 'plugin'
}

function packageLabel(pkg: PluginCliLocalPackageItem): string {
  return inferPackageType(pkg) === 'bundle' ? '整合包' : '插件包'
}

function packageTagType(pkg: PluginCliLocalPackageItem): 'primary' | 'success' {
  return inferPackageType(pkg) === 'bundle' ? 'success' : 'primary'
}

function formatSize(sizeBytes: number): string {
  if (sizeBytes < 1024) return `${sizeBytes} B`
  if (sizeBytes < 1024 * 1024) return `${(sizeBytes / 1024).toFixed(1)} KB`
  return `${(sizeBytes / (1024 * 1024)).toFixed(1)} MB`
}

function formatTime(raw: string): string {
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return raw
  return new Intl.DateTimeFormat(locale.value, {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date)
}
</script>

<style scoped>
.result-card {
  border-radius: var(--nk-r-card);
  background: var(--nk-card);
  border-color: var(--nk-card-edge);
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-3);
}

.card-header > span:not(.el-tag) {
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.package-header-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  max-width: 100%;
}

.package-list-meta {
  display: flex;
  gap: var(--nk-s-2);
  margin-bottom: var(--nk-s-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  word-break: break-all;
}

.package-list-meta__label {
  flex-shrink: 0;
}

.package-list-meta__value {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

.package-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.package-list__inner {
  display: flex;
  flex-direction: column;
  gap: 10px;
  position: relative;
}

.package-list-item {
  width: 100%;
  border: 1px solid var(--nk-card-edge);
  background: var(--nk-card);
  border-radius: var(--nk-r-ctl);
  padding: var(--nk-s-3) 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  text-align: left;
  cursor: pointer;
  transition:
    box-shadow var(--nk-t-base) var(--nk-ease),
    border-color var(--nk-t-base) var(--nk-ease),
    background-color var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease),
    opacity var(--nk-t-base) var(--nk-ease);
}

.package-list-item:hover {
  border-color: var(--nk-primary);
  filter: var(--nk-hover);
  box-shadow: var(--nk-hover-ring), var(--nk-card-shadow);
}

.package-list-item--active {
  border-color: var(--nk-primary);
  background: var(--nk-primary-soft);
}

/* ── Package list item transitions ── */
.pkg-item-enter-active,
.pkg-item-leave-active {
  transition:
    transform var(--nk-t-base) var(--nk-ease),
    opacity var(--nk-t-base) var(--nk-ease);
}

.pkg-item-enter-active {
  transition-delay: calc(var(--item-i, 0) * 35ms);
}

.pkg-item-enter-from {
  opacity: 0;
  transform: translateY(calc(var(--nk-rise-shift, 14px) * 0.6));
}

.pkg-item-leave-to {
  opacity: 0;
  transform: translateY(calc(var(--nk-rise-shift, 14px) * -0.6));
}

.pkg-item-enter-to,
.pkg-item-leave-from {
  opacity: 1;
  transform: translateY(0);
}

.pkg-item-leave-active {
  position: absolute;
  z-index: 0;
  pointer-events: none;
}

.pkg-item-move {
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.package-list-item__main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.package-list-item__title {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-wrap: wrap;
}

.package-list-item__name {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--nk-ink);
  word-break: break-all;
}

.package-list-item__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
}

.package-list-item__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex-shrink: 0;
}

@media (max-width: 980px) {
  .package-list-item {
    flex-direction: column;
    align-items: flex-start;
  }

  .package-list-item__actions {
    width: 100%;
    justify-content: flex-start;
    flex-wrap: wrap;
  }
}

@media (prefers-reduced-motion: reduce) {
  .package-list-item,
  .pkg-item-enter-active,
  .pkg-item-leave-active,
  .pkg-item-move {
    transition: none;
  }

  .pkg-item-enter-from,
  .pkg-item-leave-to {
    transform: none;
  }
}
</style>
