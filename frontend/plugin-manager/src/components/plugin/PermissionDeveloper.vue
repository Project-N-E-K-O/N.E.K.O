<template>
  <!-- What developers look at about a plugin's permissions: each item under its own id, the
       [permissions] table of its plugin.toml, where the scan found each use, and which source
       the plugin was read from. -->
  <div class="perm-dev">
    <pre v-if="manifestText" class="perm-dev__toml">{{ manifestText }}</pre>
    <p v-else class="perm-dev__muted">{{ t('pluginConsent.tab.developer.manifestNone') }}</p>
    <div v-if="panel.rows.length" class="perm-dev__table-wrap">
      <table class="perm-dev__table">
        <thead>
          <tr>
            <th>{{ t('pluginConsent.tab.developer.name') }}</th>
            <th>{{ t('pluginConsent.tab.developer.id') }}</th>
            <th>{{ t('pluginConsent.tab.developer.declaration') }}</th>
            <th>{{ t('pluginConsent.tab.developer.scan') }}</th>
            <th>{{ t('pluginConsent.tab.developer.state') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in panel.rows" :key="row.permission">
            <td>{{ label(row.permission) }}</td>
            <td><code>{{ row.permission }}</code></td>
            <td>
              {{
                row.declared
                  ? [row.declared.level, row.declared.background ? 'background' : null].filter(Boolean).join(' · ')
                  : t('pluginConsent.tab.developer.scanFound')
              }}
            </td>
            <td :data-test="`dev-scan-${row.permission}`">
              {{ row.scan ? t('pluginConsent.tab.scanSummary', { files: row.scan.files, sites: row.scan.sites }) : '—' }}
            </td>
            <td :data-test="`dev-state-${row.permission}`">
              {{ [row.state, row.condition].filter(Boolean).join(' · ') }}
              <span v-if="row.condition && hasConditionLine(row)" class="perm-dev__tag">
                {{ t('pluginConsent.tab.condition.selfReported') }}
              </span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <ul v-if="locations.length" class="perm-dev__list">
      <li v-for="(item, index) in locations" :key="index"><code>{{ item }}</code></li>
    </ul>
    <ul v-if="warnings.length" class="perm-dev__list" data-test="scan-warnings">
      <li v-for="(item, index) in warnings" :key="index">{{ item }}</li>
    </ul>
    <p v-if="panel.blind_spots.not_analyzed_files && !noPermission" class="perm-dev__muted" data-test="not-analyzed">
      {{ t('pluginConsent.tab.blindSpots.notAnalyzed', { n: panel.blind_spots.not_analyzed_files }) }}
    </p>
    <p class="perm-dev__muted" data-test="source-line">
      {{ sourceLine }}
      <span v-if="!panel.source.confirmed" class="perm-dev__tag perm-dev__tag--alert" data-test="source-unconfirmed">
        {{ t('pluginConsent.tab.developer.sourceUnconfirmed') }}
      </span>
    </p>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { hasConsentWord } from '@/i18n'
import type { PermissionPanel } from '@/api/pluginPermissions'
import type { PluginScanRecord } from '@/api/pluginScan'
import { capabilityMessageKey } from '@/utils/pluginCapabilities'
import { formatUseTime, hasConditionLine, permissionsToml } from '@/utils/permissionTab'

const props = withDefaults(defineProps<{
  panel: PermissionPanel
  /** The last scan report, for its warnings; the panel does not carry them. */
  scan?: PluginScanRecord | null
  /** "Needs no permission" already says how many files the scan does not read. */
  noPermission?: boolean
}>(), { scan: null, noPermission: false })
const { t } = useI18n()

function label(permission: string) {
  const key = capabilityMessageKey(permission, 'title')
  return hasConsentWord(key) ? t(key) : permission
}

const manifestText = computed(() => permissionsToml(props.panel.developer.manifest_permissions ?? null))

const locations = computed(() => {
  const out: string[] = []
  for (const [permission, findings] of Object.entries(props.panel.developer.findings)) {
    for (const finding of findings) {
      out.push(`${permission}  ${finding.file ?? '?'}:${finding.line ?? '?'}  ${finding.method ?? ''}`.trim())
    }
  }
  for (const spot of props.panel.developer.blind_spots) {
    out.push(`${spot.type}  ${spot.file ?? '?'}:${spot.line ?? '?'}`)
  }
  return out
})

/** Warnings of the last scan (budget, unreadable files). */
const warnings = computed(() =>
  (props.scan?.analysis.warnings ?? []).map((warning) => {
    const key = `pluginConsent.warnings.${warning.code}`
    const text = hasConsentWord(key) ? t(key) : warning.code
    return warning.file ? `${text} (${warning.file})` : text
  }),
)

const sourceLine = computed(() => {
  const { analysis, source } = props.panel
  const unknown = t('pluginConsent.tab.developer.unknown')
  return [
    t('pluginConsent.tab.developer.analyzer', { version: analysis.analyzer_version || unknown }),
    t('pluginConsent.tab.developer.scannedAt', {
      date: analysis.analyzed_at ? formatUseTime(analysis.analyzed_at, t) : unknown,
    }),
    t('pluginConsent.tab.developer.source', { channel: source.channel || unknown }) +
      (source.fingerprint8 ? t('pluginConsent.tab.developer.fingerprint', { fp: source.fingerprint8 }) : ''),
  ].join(' · ')
})
</script>

<style scoped>
.perm-dev { display: grid; gap: var(--nk-s-4); min-width: 0; color: var(--nk-ink); }
.perm-dev code, .perm-dev__toml { font-family: var(--nk-font-mono); letter-spacing: 0; }
.perm-dev__toml {
  margin: 0; padding: var(--nk-s-4); border-radius: var(--nk-r-ctl); background: var(--nk-surface-sunken); color: var(--nk-ink);
  font-size: var(--nk-fs-xs); line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere;
}
.perm-dev__table-wrap { min-width: 0; overflow-x: auto; }
.perm-dev__table { width: 100%; border-collapse: collapse; font-size: var(--nk-fs-sm); overflow-wrap: anywhere; }
.perm-dev__table th, .perm-dev__table td { padding: 8px var(--nk-s-3) 8px 0; border-bottom: 1px solid var(--nk-line); text-align: left; vertical-align: top; }
.perm-dev__table th { color: var(--nk-ink-3); font-weight: 500; }
.perm-dev__list { display: grid; gap: var(--nk-s-1); margin: 0; padding: 0; list-style: none; font-size: var(--nk-fs-xs); overflow-wrap: anywhere; }
.perm-dev__muted { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.perm-dev__tag { display: inline-block; padding: 0 6px; border-radius: var(--nk-r-mark); background: var(--nk-surface-sunken); color: var(--nk-ink-2); font-size: var(--nk-fs-xs); line-height: 20px; }
.perm-dev__tag--alert { background: var(--nk-danger-soft); color: var(--nk-danger); }
</style>
