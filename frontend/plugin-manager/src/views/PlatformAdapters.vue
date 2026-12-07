<template>
  <div class="platform-page">
    <header class="platform-heading">
      <div>
        <p class="eyebrow">NEKO / CONNECTIONS</p>
        <h1>{{ t('title') }}</h1>
        <p class="subtitle">{{ t('subtitle') }}</p>
      </div>
      <el-button :icon="Refresh" :loading="loading" @click="refresh">{{ t('refresh') }}</el-button>
    </header>
    <el-input
      v-model="query"
      class="platform-search"
      :prefix-icon="Search"
      :placeholder="t('search')"
      :aria-label="t('search')"
      clearable
    />
    <el-alert v-if="catalogError || pluginError" :title="t('statusError')" type="warning" :closable="false" />
    <section class="platform-catalog" :aria-label="t('title')">
      <article
        v-for="platform in platforms"
        :key="platform.id"
        class="platform-card"
        :data-testid="`${platform.mark.toLowerCase()}-platform-card`"
      >
        <header class="card-heading">
          <div class="platform-mark" aria-hidden="true">{{ platform.mark }}</div>
          <span
            class="connection-state"
            :class="{
              online: platform.state === 'connected',
              warning: platform.status_error,
            }"
            role="status"
            ><i />{{ stateLabel(platform) }}</span
          >
        </header>
        <h2>{{ platformName(platform) }}</h2>
        <p class="card-description">{{ platformDescription(platform) }}</p>
        <div class="capabilities">
          <span v-for="capability in platform.capabilities" :key="capability">{{
            te(capability) ? t(capability) : capability
          }}</span>
        </div>
        <p v-if="platform.status_error" class="status-error">{{ t('statusError') }}</p>
        <footer class="card-footer">
          <span>{{
            platform.status_error
              ? '—'
              : t(platform.configured ? 'configured' : 'notConfigured')
          }}</span>
          <router-link :to="`/adapters/${encodeURIComponent(platform.id)}`"
            >{{ t(platform.configured ? 'manage' : 'configure')
            }}<el-icon><ArrowRight /></el-icon
          ></router-link>
        </footer>
      </article>
      <article v-for="adapter in pluginAdapters" :key="adapter.id" class="platform-card">
        <h2>{{ adapter.name }}</h2>
        <p class="card-description">{{ adapter.description }}</p>
        <footer class="card-footer">
          <router-link :to="`/adapter/${encodeURIComponent(adapter.id)}/ui`"
            :aria-label="adapter.name">{{ t('manage') }}<el-icon><ArrowRight /></el-icon></router-link>
        </footer>
      </article>
    </section>
    <div v-if="!loading && !catalogError && !pluginError && !platforms.length && !pluginAdapters.length" class="search-empty" role="status">
      <p>{{ t('noResults') }}</p>
      <el-button @click="query = ''">{{ t('clear') }}</el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowRight, Refresh, Search } from '@element-plus/icons-vue'
import { getPlatformAdapters, type PlatformAdapterStatus } from '@/api/platformAdapters'
import { usePluginStore } from '@/stores/plugin'
import { platformPresentation } from './platformAdapterCatalog'
import { platformAdapterMessages } from './platformAdapterMessages'
const { t, te } = useI18n({
  useScope: 'local',
  messages: platformAdapterMessages,
  fallbackLocale: 'en-US',
})
const query = ref('')
const catalogLoading = ref(false)
const pluginLoading = ref(false)
const loading = computed(() => catalogLoading.value || pluginLoading.value)
const pluginStore = usePluginStore()
const pluginAdapters = computed(() => pluginStore.pluginSummariesWithStatus.filter(adapter =>
  adapter.type === 'adapter' && adapter.id !== 'mcp_adapter' &&
  [adapter.id, adapter.name].some(value => value.toLocaleLowerCase().includes(query.value.trim().toLocaleLowerCase()))
))
const catalog = ref<PlatformAdapterStatus[]>([])
const catalogError = ref(false)
const pluginError = ref(false)
const platformName = (platform: PlatformAdapterStatus) => {
  const presentation = platformPresentation(platform.id)
  return presentation ? t(presentation.nameKey) : platform.name
}
const platformDescription = (platform: PlatformAdapterStatus) => {
  const presentation = platformPresentation(platform.id)
  return presentation ? t(presentation.descriptionKey) : platform.description
}
const platforms = computed(() =>
  catalog.value.filter((platform) =>
    [platform.id, platformName(platform)].some((value) =>
      value.toLocaleLowerCase().includes(query.value.trim().toLocaleLowerCase())
    )
  )
)
let disposed = false
let timer: ReturnType<typeof setTimeout> | undefined
function stateLabel(platform: PlatformAdapterStatus) {
  if (platform.status_error) return t('unknown')
  if (!platform.configured) return t('pending')
  return t(platform.state === 'error' ? 'failed' : platform.state)
}
async function refreshPlugins() {
  if (pluginLoading.value || disposed) return
  pluginLoading.value = true
  try {
    await pluginStore.fetchPluginSummaries()
    if (!disposed) pluginError.value = false
  } catch {
    if (!disposed) pluginError.value = true
  } finally {
    if (!disposed) pluginLoading.value = false
  }
}
async function refresh() {
  await Promise.all([refreshCatalog(), refreshPlugins()])
}
async function refreshCatalog() {
  if (catalogLoading.value || disposed) return
  catalogLoading.value = true
  try {
    const result = await getPlatformAdapters()
    if (!disposed) {
      catalog.value = result.adapters
      catalogError.value = false
    }
  } catch {
    if (!disposed) {
      catalogError.value = true
      catalog.value = catalog.value.map((platform) => ({ ...platform, state: 'unknown', status_error: true }))
    }
  } finally {
    if (!disposed) catalogLoading.value = false
  }
}
async function poll() {
  if (document.visibilityState !== 'hidden') await refreshCatalog()
  if (!disposed) timer = setTimeout(poll, 5000)
}
onMounted(() => {
  void refreshPlugins()
  void poll()
})
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
})
</script>

<style scoped>
.platform-page {
  max-width: 1280px;
  margin: 0 auto;
  padding: 28px;
  display: flex;
  flex-direction: column;
  gap: 26px;
}
.platform-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
}
.eyebrow {
  color: var(--el-color-primary);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.16em;
  margin: 0 0 10px;
}
h1 {
  margin: 0;
  font-size: 26px;
}
.subtitle {
  color: var(--el-text-color-secondary);
  margin: 10px 0 0;
  font-size: 14px;
}
.platform-search {
  max-width: 380px;
}
.platform-catalog {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 320px), 1fr));
  gap: 20px;
}
.platform-card {
  border: 1px solid var(--el-border-color-light);
  border-radius: 16px;
  background: var(--el-bg-color);
  padding: 24px;
  min-width: 0;
}
.card-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.platform-mark {
  width: 48px;
  height: 48px;
  display: grid;
  place-items: center;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  border-radius: 14px;
  font-weight: 800;
  font-size: 20px;
}
h2 {
  font-size: 18px;
  margin: 20px 0 10px;
}
.card-description {
  line-height: 1.8;
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.connection-state {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.connection-state i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}
.online {
  color: var(--el-color-success);
}
.warning,
.status-error {
  color: var(--el-color-warning);
}
.capabilities {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 18px 0 24px;
}
.capabilities span {
  background: var(--el-fill-color-light);
  color: var(--el-text-color-regular);
  font-size: 11px;
  padding: 4px 8px;
  border-radius: 5px;
}
.card-footer {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: center;
  border-top: 1px solid var(--el-border-color-lighter);
  padding-top: 18px;
  font-size: 12px;
}
.card-footer > span {
  color: var(--el-text-color-secondary);
}
.card-footer a {
  display: flex;
  gap: 6px;
  align-items: center;
  color: var(--el-color-primary);
  text-decoration: none;
  font-weight: 600;
}
.search-empty {
  text-align: center;
  padding: 50px 0;
  color: var(--el-text-color-secondary);
}
@media (max-width: 600px) {
  .platform-page {
    padding: 18px 14px;
  }
  .platform-heading {
    align-items: flex-start;
  }
  h1 {
    font-size: 22px;
  }
}
</style>
