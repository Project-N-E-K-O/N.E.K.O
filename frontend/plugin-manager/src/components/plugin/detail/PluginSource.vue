<template>
  <!-- Where the plugin came from: one line, and the details of the installation folded under it. -->
  <div v-if="channel" class="plugin-source" data-testid="plugin-source">
    <FoldRow v-if="details.length" :title="d('source.title')" :hint="line" class="plugin-source__fold">
      <dl class="plugin-source__list">
        <template v-for="row in details" :key="row.label">
          <dt>{{ row.label }}</dt>
          <dd class="plugin-source__code">{{ row.value }}</dd>
        </template>
      </dl>
    </FoldRow>
    <p v-else class="plugin-source__line"><span class="plugin-source__label">{{ d('source.title') }}</span>{{ line }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import FoldRow from '@/components/console/FoldRow.vue'
import type { PluginInstallSourceDetailImported, PluginInstallSourceDetailMarket, PluginMeta } from '@/types/api'
import { usePluginDetailWords } from './words'

const props = defineProps<{ plugin: Pick<PluginMeta, 'source' | 'install_source'> }>()
const { t, locale } = useI18n()
const { d } = usePluginDetailWords()

const install = computed(() => props.plugin.install_source)
/** A workbench project has a registry source instead of an installation record. */
const channel = computed(() => {
  if (props.plugin.source === 'project') return 'project'
  const source = install.value?.source
  return source && source !== 'unknown' ? source : null
})
const market = computed<PluginInstallSourceDetailMarket | null>(() => {
  const detail = install.value?.source_detail
  return channel.value === 'market' && detail && 'plugin_market_id' in detail ? detail : null
})
const imported = computed<PluginInstallSourceDetailImported | null>(() => {
  const detail = install.value?.source_detail
  return channel.value === 'imported' && detail && 'package_filename' in detail ? detail : null
})
const installedAt = computed(() => {
  const raw = install.value?.installed_at
  if (!raw || channel.value === 'project') return ''
  const date = new Date(raw)
  return Number.isNaN(date.getTime()) ? raw : new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium' }).format(date)
})
const releaseChannel = computed(() => {
  const name = market.value?.channel
  if (!name) return ''
  return name === 'stable' || name === 'beta' ? t(`plugins.installSource.channelLabels.${name}`) : name
})

const line = computed(() => [
  t(`plugins.installSource.channel.${channel.value}`),
  releaseChannel.value,
  installedAt.value ? d('source.installedOn', { date: installedAt.value }) : '',
].filter(Boolean).join(' · '))

const details = computed(() => {
  const label = (key: string) => t(`plugins.installSource.labels.${key}`)
  const rows: Array<{ label: string; value: string }> = []
  if (market.value) {
    rows.push({ label: label('marketId'), value: market.value.plugin_market_id })
    rows.push({ label: label('version'), value: market.value.version })
    if (market.value.previous_version) rows.push({ label: label('previousVersion'), value: market.value.previous_version })
    if (market.value.package_sha256) rows.push({ label: 'SHA-256', value: market.value.package_sha256 })
  } else if (imported.value) {
    rows.push({ label: label('packageFilename'), value: imported.value.package_filename })
    if (imported.value.package_sha256) rows.push({ label: 'SHA-256', value: imported.value.package_sha256 })
  }
  return rows
})
</script>

<style scoped>
.plugin-source { margin-top: var(--nk-s-4); }
.plugin-source__line { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.plugin-source__label { margin-inline-end: var(--nk-s-4); color: var(--nk-ink-3); }
.plugin-source__list { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px var(--nk-s-5); margin: 0; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.plugin-source__list dt { color: var(--nk-ink-3); }
.plugin-source__list dd { margin: 0; min-width: 0; color: var(--nk-ink); overflow-wrap: anywhere; }
.plugin-source__list .plugin-source__code { font-family: var(--nk-font-mono); letter-spacing: 0; }
</style>
