<template>
  <div class="familiar-runtime">
    <header v-if="!embedded" class="page-heading">
      <div>
        <h1>{{ t('power.runtime.title') }}</h1>
        <p>{{ t('power.runtime.subtitle') }}</p>
      </div>
    </header>

    <el-tabs v-model="tab" data-testid="runtime-tabs" :class="{ 'runtime-tabs--bare': embedded }">
      <el-tab-pane v-if="shown('runtime')" :label="t('power.runtime.tabs.runtime')" name="runtime">
        <RuntimeTab @loaded="runtime = $event" />
      </el-tab-pane>
      <el-tab-pane v-if="shown('plugins')" :label="t('power.runtime.tabs.plugins')" name="plugins" lazy>
        <DshPluginsTab :plugins="runtime?.plugins ?? []" :installed="runtime?.dsh.installed ?? false" />
      </el-tab-pane>
      <el-tab-pane v-if="shown('cron')" :label="t('power.runtime.tabs.cron')" name="cron" lazy>
        <CronTab />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useConsolePlace, useConsoleEmbedded } from '@/components/layout/consoleNav'
import type { RuntimeView } from '@/api/console'
import DshPluginsTab from '@/components/power/DshPluginsTab.vue'
import RuntimeTab from '@/components/power/RuntimeTab.vue'

const CronTab = defineAsyncComponent(() => import('@/components/power/CronTab.vue'))

const TABS = ['runtime', 'plugins', 'cron']
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const runtime = ref<RuntimeView | null>(null)
// In the console its tabs are spread out: the schedule under the familiars (the head chooses the tab,
// and this page's own heading and tabs are left out), the runtime itself and its plugins in the
// developer center (this page as it was, with those two tabs only). The settings that were tabs here
// are cards of the settings' pages (views/SettingsCommon.vue, SettingsAdvanced.vue).
const place = useConsolePlace()
const embedded = useConsoleEmbedded()
const RUNTIME_TABS = ['runtime', 'plugins']
const shown = (name: string) => {
  if (place?.value.section === 'developer') return RUNTIME_TABS.includes(name)
  return !embedded.value || !RUNTIME_TABS.includes(name)
}
// The open tab is part of the address, so a link can point at one of them. Under a head it is the
// head's current tab while that is one of this page's; once the head moved on to a tab of another page
// (the rules), this page is on its way out: it keeps showing the tab it was opened on.
const ownTab = place?.value.tab ?? null
const tab = computed({
  get: () => {
    const headTab = place?.value.tab
    const chosen = embedded.value ? (TABS.includes(String(headTab)) ? headTab : ownTab) : route.query.tab
    return TABS.includes(String(chosen)) ? String(chosen) : 'runtime'
  },
  set: (name: string) => void router.replace({ query: { ...route.query, tab: name === 'runtime' ? undefined : name } }),
})
</script>

<style scoped>
.familiar-runtime { max-width: 1100px; margin: 0 auto; padding: var(--nk-s-6); }
/* Under a head, the head's tabs choose: the page's own row of tabs is left out. */
.runtime-tabs--bare > :deep(.el-tabs__header) { display: none; }
.page-heading { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 18px; }
h1 { margin: 0 0 8px; font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track); }
.page-heading p { margin: 0; color: var(--nk-ink-2); line-height: 1.6; }
</style>
