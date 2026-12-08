<template>
  <section class="archive-section">
    <header class="archive-header">
      <div class="archive-header__title-group">
        <h3 class="archive-header__title nk-capbox">
          {{ t('packageManager.localPackages') }}
        </h3>
        <span class="archive-header__count nk-capbox--small">{{ totalCount }}</span>
      </div>

      <div class="archive-header__actions">
        <div
          class="archive-filter-tabs"
          role="tablist"
          :aria-label="t('packageManager.filterPackages')"
        >
          <button
            v-for="tab in filterTabs"
            :key="tab.value"
            type="button"
            role="tab"
            class="archive-filter-tab"
            :class="{ 'is-active': packageFilterType === tab.value }"
            :aria-selected="packageFilterType === tab.value"
            @click="$emit('update:packageFilterType', tab.value)"
          >
            {{ tab.label }}
          </button>
        </div>

        <el-button size="small" text :loading="loading" @click="$emit('refresh')">
          {{ t('common.refresh') }}
        </el-button>
      </div>
    </header>

    <div v-if="targetDir" class="package-list-meta">
      <span class="package-list-meta__label">{{ t('packageManager.dirLabel') }}</span>
      <span class="package-list-meta__value">{{ targetDir }}</span>
    </div>

    <p v-if="!loading && packages.length === 0" class="archive-empty">
      {{ t('packageManager.emptyArchives') }}
    </p>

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
            <div class="package-list-item__name">{{ pkg.name }}</div>
            <div class="package-list-item__meta">
              <span class="package-list-item__kind">{{ packageLabel(pkg) }}</span>
              <span>{{ formatSize(pkg.size_bytes) }}</span>
              <span>{{ formatTime(pkg.modified_at) }}</span>
            </div>
          </div>

          <div class="package-list-item__actions">
            <el-button size="small" text @click.stop="$emit('inspect', pkg)">
              {{ t('packageManager.actionInspect') }}
            </el-button>
            <el-button size="small" text @click.stop="$emit('verify', pkg)">
              {{ t('packageManager.actionVerify') }}
            </el-button>
            <el-button
              size="small"
              type="primary"
              plain
              @click.stop="$emit('prepareInstall', pkg)"
            >
              {{ t('packageManager.actionInstall') }}
            </el-button>
          </div>
        </div>
      </TransitionGroup>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { PluginCliLocalPackageItem } from '@/api/pluginCli'

const { t, locale } = useI18n()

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

const filterTabs = computed<Array<{ value: 'all' | 'plugin' | 'bundle'; label: string }>>(() => [
  { value: 'all', label: t('packageManager.filterAll') },
  { value: 'plugin', label: t('packageManager.filterPlugin') },
  { value: 'bundle', label: t('packageManager.filterBundle') },
])

function inferPackageType(pkg: PluginCliLocalPackageItem): 'plugin' | 'bundle' {
  return pkg.name.toLowerCase().endsWith('.neko-bundle') ? 'bundle' : 'plugin'
}

function packageLabel(pkg: PluginCliLocalPackageItem): string {
  return inferPackageType(pkg) === 'bundle'
    ? t('packageManager.filterBundle')
    : t('packageManager.filterPlugin')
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
.archive-section {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
}

.archive-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-3);
}

.archive-header__title-group {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
}

.archive-header__title {
  margin: 0;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}

.archive-header__count {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink-2);
}

.archive-header__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  max-width: 100%;
}

/* ── Lightweight underline tabs (replaces heavy capsule segmented group) ── */
.archive-filter-tabs {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-3);
  border-bottom: 1px solid var(--nk-line);
}

.archive-filter-tab {
  position: relative;
  appearance: none;
  border: 0;
  background: transparent;
  padding: 4px 2px 6px;
  font-family: var(--nk-font);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  cursor: pointer;
  white-space: nowrap;
  transition: color var(--nk-t-base) var(--nk-ease);
}

.archive-filter-tab::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: -1px;
  height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--nk-primary);
  opacity: 0;
  transform: scaleX(0.4);
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease);
}

.archive-filter-tab:hover {
  color: var(--nk-ink);
}

.archive-filter-tab.is-active {
  color: var(--nk-primary-ink);
  font-weight: 500;
}

.archive-filter-tab.is-active::after {
  opacity: 1;
  transform: scaleX(1);
}

.archive-filter-tab:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
  border-radius: 3px;
}

.package-list-meta {
  display: flex;
  gap: var(--nk-s-2);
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

.archive-empty {
  margin: var(--nk-s-3) 0 var(--nk-s-2);
  text-align: center;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.package-list {
  display: flex;
  flex-direction: column;
}

.package-list__inner {
  display: flex;
  flex-direction: column;
  position: relative;
}

/* ── Flat hairline rows (no card-inside-card boxes) ── */
.package-list-item {
  width: 100%;
  border-top: 1px solid var(--nk-line);
  border-radius: var(--nk-r-row);
  padding: 10px var(--nk-s-2);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  text-align: left;
  cursor: pointer;
  transition:
    background-color var(--nk-t-base) var(--nk-ease),
    opacity var(--nk-t-base) var(--nk-ease);
}

.package-list-item:first-child {
  border-top-color: transparent;
}

.package-list-item:hover {
  background: var(--nk-primary-soft);
}

.package-list-item:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
}

.package-list-item--active {
  background: var(--nk-primary-soft);
  box-shadow: inset 2px 0 0 var(--nk-primary);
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
  gap: 4px;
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
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
}

.package-list-item__kind {
  font-family: var(--nk-font);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-primary-ink);
}

.package-list-item__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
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
  }
}

@media (prefers-reduced-motion: reduce) {
  .archive-filter-tab,
  .archive-filter-tab::after,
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
