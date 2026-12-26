<template>
  <!-- A market plugin, opened from its card: what it is, its versions, comments, feedback. One section
       at a time under a row of section tabs; installing and updating sit in the foot. -->
  <ConsoleDrawer
    :model-value="visible"
    :title="displayPlugin.name"
    :close-label="w('market.drawer.close')"
    :destroy-on-close="true"
    drawer-class="market-plugin-drawer"
    @update:model-value="emit('update:visible', $event)"
  >
    <template #sub>
      <span class="market-plugin-detail__meta" data-testid="market-drawer-meta">
        <span>{{ w('market.drawer.by', { author: displayPlugin.author.name || t('market.unknownAuthor') }) }}</span>
        <template v-if="typeof displayPlugin.downloads === 'number'">
          <span class="market-plugin-detail__sep" aria-hidden="true">·</span>
          <span class="market-plugin-detail__num">{{ w('market.downloads', { count: formatCount(displayPlugin.downloads) }, displayPlugin.downloads) }}</span>
        </template>
        <template v-if="actionablePlugin.version">
          <span class="market-plugin-detail__sep" aria-hidden="true">·</span>
          <span class="market-plugin-detail__num">v{{ actionablePlugin.version }}</span>
        </template>
        <span v-if="effectiveAction.installed" class="market-plugin-detail__chip">
          {{ effectiveAction.effectiveSource === 'builtin' ? t('market.usingBuiltin') : t('market.installed') }}
        </span>
      </span>
      <span v-if="displayPlugin.short_description || displayPlugin.description" class="market-plugin-detail__lead">
        {{ displayPlugin.short_description || displayPlugin.description }}
      </span>
      <span v-if="displayPlugin.tags.length || displayPlugin.zone" class="market-plugin-detail__tags">
        <span v-if="displayPlugin.zone" class="market-plugin-detail__chip">{{ zoneLabel(displayPlugin.zone) }}</span>
        <span v-for="tag in displayPlugin.tags" :key="tag" class="market-plugin-detail__chip market-plugin-detail__chip--quiet">{{ tag }}</span>
      </span>
    </template>

    <template #tabs>
      <SectionTabs v-model="activeTab" :items="sectionTabs" :label="displayPlugin.name" id-prefix="market-plugin" />
    </template>

    <div
      id="market-plugin-panel"
      :key="openings"
      class="market-plugin-detail"
      role="tabpanel"
      :aria-labelledby="`market-plugin-tab-${activeTab}`"
      :aria-busy="loading"
      data-testid="market-plugin-detail"
    >
      <p v-if="effectiveAction.kind === 'blocked' && effectiveAction.effectiveSource === 'market'">
        {{ t('market.missingInstalledVersion') }}
      </p>
      <p v-if="loadFailed" class="market-plugin-detail__load-error" role="alert">{{ t('market.detailLoadFailed') }}</p>
      <!-- One section at a time; the sections already opened are kept while the drawer is open (a comment
           still being sent when the user looks at the versions lands in the list they come back to). -->
      <MotionTransition preset="page">
        <KeepAlive>
        <DrawerSection :key="activeTab" v-slot="{ tab }" :tab="activeTab">
        <section class="market-plugin-detail__section" :data-section="tab">
          <template v-if="tab === 'readme'">
            <!-- README 经过转义后再渲染有限 Markdown，远端内容不能注入 HTML。 -->
            <div
              v-if="readmeSource"
              class="market-plugin-detail__readme markdown-body"
              v-html="readmeHtml"
              @click="handleReadmeClick"
              @auxclick.middle="handleReadmeClick"
            />
            <p v-else class="market-plugin-detail__none">{{ loading ? t('common.loading') : t('market.detailReadmeUnavailable') }}</p>
            <p class="market-plugin-detail__facts">
              <span>{{ t('market.detailPublished') }}{{ formatDate(displayPlugin.created_at) }}</span>
              <span>{{ t('market.detailUpdated') }}{{ formatDate(displayPlugin.updated_at) }}</span>
              <span v-if="displayPlugin.rating_count">{{ t('market.detailRatings', { count: displayPlugin.rating_count }) }} · {{ formatRating(displayPlugin.rating_average ?? Number.NaN) }}</span>
            </p>
          </template>
          <template v-else-if="tab === 'versions'">
            <ol v-if="versions.length" class="market-plugin-detail__versions">
              <li v-for="version in versions" :key="version.id" class="market-plugin-detail__version">
                <div class="market-plugin-detail__version-head">
                  <strong>v{{ version.version }}</strong>
                  <span class="market-plugin-detail__chip market-plugin-detail__chip--quiet">{{ version.channel }}</span>
                  <span v-if="version.is_latest" class="market-plugin-detail__chip">{{ t('market.detailLatest') }}</span>
                  <time>{{ formatDate(version.created_at) }}</time>
                </div>
                <p v-if="version.changelog">{{ version.changelog }}</p>
              </li>
            </ol>
            <p v-else class="market-plugin-detail__none">{{ loading ? t('common.loading') : t('common.noData') }}</p>
          </template>
          <MarketPluginComments
            v-else-if="tab === 'comments'"
            :key="`comments-${plugin.rawId}`"
            :plugin-id="plugin.rawId"
            @feedback-changed="emit('feedback-changed')"
          />
          <MarketPluginIssues
            v-else
            :key="`issues-${plugin.rawId}`"
            :plugin-id="plugin.rawId"
            @feedback-changed="emit('feedback-changed')"
          />
        </section>
        </DrawerSection>
        </KeepAlive>
      </MotionTransition>
    </div>

    <template #footer>
      <el-button v-if="actionablePlugin.github_repo" class="market-plugin-detail__source" @click="openRepository">
        {{ w('market.drawer.source') }}
      </el-button>
      <el-button
        v-if="showUpgrade"
        type="primary"
        :loading="upgrading"
        :disabled="upgrading"
        data-testid="market-drawer-action"
        @click="emit('upgrade', actionablePlugin)"
      >
        {{ upgrading ? t('market.upgrading') : t('market.upgradeTo', { version: actionablePlugin.version }) }}
      </el-button>
      <el-button v-else-if="effectiveAction.kind === 'blocked'" type="primary" disabled data-testid="market-drawer-action">{{ t('market.autoUpgradeBlocked') }}</el-button>
      <el-button v-else-if="effectiveAction.kind === 'builtin'" type="primary" disabled data-testid="market-drawer-action">{{ t('market.usingBuiltin') }}</el-button>
      <el-button v-else-if="effectiveAction.kind === 'installed'" type="primary" disabled data-testid="market-drawer-action">{{ t('market.installed') }}</el-button>
      <el-button v-else type="primary" :loading="installing" :disabled="installing || !actionablePlugin.has_release" data-testid="market-drawer-action" @click="emit('install', actionablePlugin)">
        {{ actionablePlugin.has_release ? (installing ? t('market.installing') : t('market.install')) : t('market.noVersionAvailable') }}
      </el-button>
    </template>
  </ConsoleDrawer>
</template>

<script setup lang="ts">
import { computed, defineComponent, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import ConsoleDrawer from '@/components/console/ConsoleDrawer.vue'
import SectionTabs, { type SectionTab } from '@/components/console/SectionTabs.vue'
import MotionTransition from '@/motion/MotionTransition.vue'
import { usePluginConsoleWords } from '@/components/plugin/console/words'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import {
  fetchMarketPlugin,
  fetchMarketPluginReadme,
  fetchMarketPluginVersions,
  type MarketPlugin,
  type MarketPluginReadme,
  type MarketPluginVersion,
} from '@/api/market'
import type { MarketWorkbenchItem } from '@/composables/useMarketWorkbench'
import MarketPluginComments from './MarketPluginComments.vue'
import MarketPluginIssues from './MarketPluginIssues.vue'
import { openExternalUrl } from '@/utils/openExternal'
import { resolveMarketReadmeLink } from '@/utils/marketReadmeLink'
import { compareVersion } from '@/utils/version'
import type { MarketPluginAction } from '@/utils/marketPluginInstallState'

interface Props {
  visible: boolean
  plugin: MarketWorkbenchItem
  channel: 'stable' | 'beta'
  installed?: boolean
  localVersion?: string
  installing?: boolean
  upgrading?: boolean
  action?: MarketPluginAction
}

const props = withDefaults(defineProps<Props>(), {
  installed: false,
  localVersion: undefined,
  installing: false,
  upgrading: false,
  action: undefined,
})
const emit = defineEmits<{
  'update:visible': [value: boolean]
  install: [plugin: MarketWorkbenchItem]
  upgrade: [plugin: MarketWorkbenchItem]
  'feedback-changed': []
}>()
const { t, te, locale } = useI18n()
const { w } = usePluginConsoleWords()
const loading = ref(false)
const loadFailed = ref(false)
const detail = ref<MarketPlugin | null>(null)
const versions = ref<MarketPluginVersion[]>([])
const repositoryReadme = ref<MarketPluginReadme | null>(null)
const activeTab = ref('readme')
/** One section of the drawer, kept alive by its tab: what it shows depends on its own `tab` only. */
const DrawerSection = defineComponent({
  name: 'MarketDrawerSection',
  props: { tab: { type: String, required: true } },
  setup: (props, { slots }) => () => slots.default?.({ tab: props.tab }),
})
/** Bumped each time the drawer opens: the sections kept from the last opening start over. */
const openings = ref(0)

let detailLoadSeq = 0
const displayPlugin = computed(() => detail.value || props.plugin)
const actionablePlugin = computed<MarketWorkbenchItem>(() => ({
  ...props.plugin,
  ...detail.value,
  id: props.plugin.id,
  rawId: props.plugin.rawId,
  searchIndex: props.plugin.searchIndex,
  // 列表请求已按当前 channel 选出可安装版本；详情接口不带 channel
  // 参数，因此不能用其默认 release 覆盖用户选定的版本。
  version: props.plugin.version,
  download_url: props.plugin.download_url,
  latest_channel: props.plugin.latest_channel,
  latest_package_sha256: props.plugin.latest_package_sha256,
  latest_payload_hash: props.plugin.latest_payload_hash,
  latest_published_at: props.plugin.latest_published_at,
  has_release: props.plugin.has_release,
}))
const readmeSource = computed(() => {
  if (repositoryReadme.value) {
    return repositoryReadme.value.availability === 'available' ? repositoryReadme.value.content || '' : ''
  }
  return displayPlugin.value.readme || ''
})
const readmeHtml = computed(() => {
  if (!readmeSource.value) return ''
  try {
    const html = marked.parse(readmeSource.value, {
      async: false,
      gfm: true,
      breaks: true,
    })
    const sanitizedHtml = DOMPurify.sanitize(html, {
      ALLOWED_TAGS: [
        'a', 'blockquote', 'br', 'code', 'del', 'details', 'div', 'em',
        'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'img', 'input', 'li',
        'ol', 'p', 'pre', 'span', 'strong', 'summary', 'table', 'tbody',
        'td', 'th', 'thead', 'tr', 'ul',
      ],
      ALLOWED_ATTR: [
        'align', 'alt', 'checked', 'class', 'colspan', 'disabled', 'height',
        'href', 'open', 'rowspan', 'src', 'start', 'title', 'type', 'width',
      ],
    })
    return rewriteReadmeUrls(sanitizedHtml)
  } catch {
    return ''
  }
})
const legacyShowUpgrade = computed(() =>
  props.installed && !!props.localVersion && !!actionablePlugin.value.version && actionablePlugin.value.has_release
    && compareVersion(props.localVersion, actionablePlugin.value.version) < 0,
)
const effectiveAction = computed<MarketPluginAction>(() => {
  if (props.action) return props.action
  if (legacyShowUpgrade.value) {
    return {
      kind: 'upgrade',
      effectiveSource: 'market',
      currentVersion: props.localVersion || '',
      targetVersion: actionablePlugin.value.version,
      installed: true,
    }
  }
  return {
    kind: props.installed ? 'installed' : actionablePlugin.value.has_release ? 'install' : 'unavailable',
    effectiveSource: props.installed ? 'market' : 'unknown',
    currentVersion: props.localVersion || '',
    targetVersion: actionablePlugin.value.version,
    installed: props.installed,
  }
})
const showUpgrade = computed(() =>
  effectiveAction.value.kind === 'upgrade' || effectiveAction.value.kind === 'override_builtin',
)

async function loadDetail() {
  const requestSeq = ++detailLoadSeq
  loading.value = true
  loadFailed.value = false
  detail.value = null
  versions.value = []
  repositoryReadme.value = null
  activeTab.value = 'readme'
  try {
    const [pluginDetail, versionList, readme] = await Promise.all([
      fetchMarketPlugin(props.plugin.rawId),
      fetchMarketPluginVersions(props.plugin.rawId, { channel: props.channel }),
      fetchMarketPluginReadme(props.plugin.rawId),
    ])
    if (requestSeq !== detailLoadSeq) return
    if (!pluginDetail) {
      loadFailed.value = true
      return
    }
    detail.value = pluginDetail
    versions.value = versionList || []
    repositoryReadme.value = readme
  } catch {
    if (requestSeq === detailLoadSeq) loadFailed.value = true
  } finally {
    if (requestSeq === detailLoadSeq) loading.value = false
  }
}

watch(
  () => [props.visible, props.plugin.rawId, props.channel] as const,
  ([visible]) => {
    if (visible) {
      openings.value += 1
      void loadDetail()
    } else {
      // 让关闭时仍在途的请求无法写回状态；下次打开会拥有新的序号。
      detailLoadSeq++
      loading.value = false
      loadFailed.value = false
    }
  },
  { immediate: true },
)

// Comments and feedback are read when their section is first opened (each section mounts its own list).
const sectionTabs = computed<SectionTab[]>(() => [
  { id: 'readme', label: w('market.drawer.sections.readme') },
  { id: 'versions', label: w('market.drawer.sections.versions'), count: versions.value.length || undefined },
  { id: 'comments', label: w('market.drawer.sections.comments') },
  { id: 'issues', label: w('market.drawer.sections.issues') },
])

function zoneLabel(zone: string): string {
  const key = `market.zones.${zone.toLowerCase()}`
  return te(key) ? t(key) : zone
}

function formatCount(value: number): string {
  return value >= 1000 ? `${(value / 1000).toFixed(1)}k` : String(value || 0)
}

function formatRating(value: number): string {
  return Number.isFinite(value) ? value.toFixed(1) : '-'
}

// In the app's language, not the browser's.
function formatDate(value?: string): string {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium' }).format(date)
}

function handleReadmeClick(event: MouseEvent) {
  const anchor = (event.target as Element | null)?.closest('a[href]')
  if (!anchor) return
  event.preventDefault()
  const href = anchor.getAttribute('href') || ''
  const url = resolveMarketReadmeLink(
    href,
    repositoryReadme.value?.repository_url || props.plugin.github_repo,
    window.location.origin,
    { sourceRef: repositoryReadme.value?.source_ref },
  )
  // 不可解析或非 HTTP(S) 链接保持在应用内无操作，绝不让浏览器默认导航。
  if (url) openExternalUrl(url)
}

function openRepository() {
  if (actionablePlugin.value.github_repo) openExternalUrl(actionablePlugin.value.github_repo)
}

function rewriteReadmeUrls(html: string): string {
  if (typeof document === 'undefined') return html
  const repositoryUrl = repositoryReadme.value?.repository_url || actionablePlugin.value.github_repo
  const sourceRef = repositoryReadme.value?.source_ref
  const container = document.createElement('div')
  container.innerHTML = html
  for (const anchor of container.querySelectorAll<HTMLAnchorElement>('a[href]')) {
    const url = resolveMarketReadmeLink(anchor.getAttribute('href') || '', repositoryUrl, window.location.origin, { sourceRef })
    if (url) anchor.href = url
    else anchor.removeAttribute('href')
  }
  for (const image of container.querySelectorAll<HTMLImageElement>('img[src]')) {
    const url = resolveMarketReadmeLink(image.getAttribute('src') || '', repositoryUrl, window.location.origin, {
      sourceRef,
      resource: 'image',
    })
    if (url) image.src = url
    else image.removeAttribute('src')
  }
  return container.innerHTML
}
</script>

<style scoped>
.market-plugin-detail { min-height: 140px; }
.market-plugin-detail__meta, .market-plugin-detail__tags { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 8px; }
.market-plugin-detail__sep { color: var(--nk-ink-3); }
.market-plugin-detail__num { font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; letter-spacing: 0; }
.market-plugin-detail__lead { display: block; margin-top: var(--nk-s-3); color: var(--nk-ink); font: var(--nk-type-hint); font-size: var(--nk-fs-md); letter-spacing: var(--nk-type-hint-track); line-height: 1.65; }
.market-plugin-detail__tags { margin-top: var(--nk-s-3); }
.market-plugin-detail__chip {
  display: inline-flex; align-items: center; height: 22px; padding: 0 9px; border-radius: var(--nk-r-pill);
  background: var(--nk-primary-soft); color: var(--nk-primary-ink); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap;
}
.market-plugin-detail__chip--quiet { background: var(--nk-surface-sunken); color: var(--nk-ink-2); }
.market-plugin-detail__load-error { margin: 0 0 var(--nk-s-4); color: var(--nk-danger); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); -webkit-user-select: text; user-select: text; }
.market-plugin-detail__none { margin: 0; color: var(--nk-ink-3); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.market-plugin-detail__readme { overflow-wrap: anywhere; color: var(--nk-ink-2); line-height: 1.7; -webkit-user-select: text; user-select: text; }
.market-plugin-detail__readme :deep(h1), .market-plugin-detail__readme :deep(h2), .market-plugin-detail__readme :deep(h3) { margin: 22px 0 10px; color: var(--nk-ink); font-weight: 500; line-height: 1.3; }
.market-plugin-detail__readme :deep(h1) { font-size: var(--nk-fs-xl); }
.market-plugin-detail__readme :deep(h2) { font-size: var(--nk-fs-lg); }
.market-plugin-detail__readme :deep(h3) { font-size: var(--nk-fs-md); }
.market-plugin-detail__readme :deep(p), .market-plugin-detail__readme :deep(ul) { margin: 0 0 var(--nk-s-3); }
.market-plugin-detail__readme :deep(ul) { padding-left: 22px; }
.market-plugin-detail__readme :deep(table) { display: block; max-width: 100%; overflow-x: auto; border-collapse: collapse; margin: 0 0 var(--nk-s-3); }
.market-plugin-detail__readme :deep(th), .market-plugin-detail__readme :deep(td) { padding: 7px 10px; border: 1px solid var(--nk-line); text-align: left; }
.market-plugin-detail__readme :deep(img) { max-width: 100%; height: auto; }
.market-plugin-detail__readme :deep(input[type='checkbox']) { margin-right: 6px; }
.market-plugin-detail__readme :deep(code) { padding: 2px 5px; border-radius: var(--nk-r-mark); background: var(--nk-surface-sunken); font-family: var(--nk-font-mono); letter-spacing: 0; }
.market-plugin-detail__readme :deep(pre) { overflow-x: auto; padding: var(--nk-s-3); border-radius: var(--nk-r-ctl); background: var(--nk-surface-sunken); font-family: var(--nk-font-mono); letter-spacing: 0; }
.market-plugin-detail__readme :deep(pre code) { padding: 0; background: transparent; }
.market-plugin-detail__readme :deep(blockquote) { margin: 0 0 var(--nk-s-3); padding-left: var(--nk-s-3); border-left: 3px solid var(--nk-line-strong); color: var(--nk-ink-2); }
/* Versions: one row each, divided by thin lines (no box per version). */
.market-plugin-detail__versions { margin: 0; padding: 0; list-style: none; }
.market-plugin-detail__version { padding: var(--nk-s-3) 0; }
.market-plugin-detail__version + .market-plugin-detail__version { border-top: 1px solid var(--nk-line); }
.market-plugin-detail__version-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.market-plugin-detail__version strong { font-family: var(--nk-font-mono); letter-spacing: 0; font-weight: 500; color: var(--nk-ink); }
.market-plugin-detail__version time { margin-inline-start: auto; color: var(--nk-ink-3); font: var(--nk-type-note); }
.market-plugin-detail__version p { margin: 7px 0 0; white-space: pre-wrap; color: var(--nk-ink-2); font: var(--nk-type-hint); line-height: 1.6; -webkit-user-select: text; user-select: text; }
.market-plugin-detail__facts { display: flex; flex-wrap: wrap; gap: var(--nk-s-2) 18px; margin: var(--nk-s-5) 0 0; padding-top: var(--nk-s-4); border-top: 1px solid var(--nk-line); color: var(--nk-ink-3); font: var(--nk-type-note); }
.market-plugin-detail__source { margin-inline-end: auto; }
</style>
