<template>
  <div v-if="embedded" class="familiar-runtime__under" data-pane="cron"><CronTab /></div>
  <div v-else class="familiar-runtime">
    <header>
      <BackLink :to="{ path: '/dev' }" :label="t('nav.developer')" />
      <h1>{{ t('power.runtime.title') }}</h1>
      <SectionTabs v-model="tab" :items="items" :label="t('power.runtime.title')" id-prefix="runtime" panel-each data-testid="runtime-tabs" />
    </header>
    <section v-for="item in items" v-show="item.id === tab" :id="`runtime-panel-${item.id}`" :key="item.id" role="tabpanel" :aria-labelledby="`runtime-tab-${item.id}`" :data-pane="item.id">
      <!-- The kinds are read whichever tab is open: what there is of the plugins comes with them. -->
      <RuntimeKinds v-if="item.id === 'runtime'" @loaded="runtime = $event" />
      <DshPluginsTab v-else-if="item.id === 'plugins' && opened.has('plugins')" :plugins="runtime?.plugins ?? []" :installed="runtime?.dsh.installed ?? false" />
      <CronTab v-else-if="opened.has(item.id)" />
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useConsolePlace } from '@/components/layout/consoleNav'
import type { RuntimeView } from '@/api/console'
import BackLink from '@/components/console/BackLink.vue'
import SectionTabs from '@/components/console/SectionTabs.vue'
import DshPluginsTab from '@/components/power/DshPluginsTab.vue'
import RuntimeKinds from '@/components/power/runtime/RuntimeKinds.vue'

const CronTab = defineAsyncComponent(() => import('@/components/power/CronTab.vue'))

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const runtime = ref<RuntimeView | null>(null)
// In the console its tabs are spread out: the schedule is a tab under the familiars' head, which
// leaves nothing of this page around it, and the kinds with the plugins of DeepSeek Harness are a page
// of the developer center. The settings that were tabs here are cards of the settings' pages
// (views/SettingsCommon.vue, SettingsAdvanced.vue).
const place = useConsolePlace()
// As it was opened: once the head moved on to a tab of another page (the rules), this one is on its
// way out, and goes on showing what it showed.
const embedded = !!place?.value.tab
const ids = place?.value.section === 'developer' ? ['runtime', 'plugins'] : ['runtime', 'plugins', 'cron']
const items = computed(() => ids.map((id) => ({ id, label: t(`power.runtime.tabs.${id}`) })))
// The open tab is part of the address, so a link can point at one of them.
const tab = computed({
  get: () => (items.value.some((item) => item.id === route.query.tab) ? String(route.query.tab) : 'runtime'),
  set: (name: string) => void router.replace({ query: { ...route.query, tab: name === 'runtime' ? undefined : name } }),
})
/** A tab is made when it is first opened, and stays. */
const opened = reactive(new Set<string>())
watch(tab, (name) => opened.add(name), { immediate: true })
</script>

<style scoped>
.familiar-runtime { box-sizing: border-box; width: 100%; max-width: var(--console-stage-w); margin: 0 auto; padding: var(--nk-s-6) var(--console-gutter) var(--nk-s-10); }
.familiar-runtime h1 { margin: var(--nk-s-2) 0 var(--nk-s-3); color: var(--nk-ink); font: var(--nk-fw-thin) var(--nk-fs-2xl)/1.3 var(--nk-font-display); letter-spacing: calc(var(--nk-ls, 1) * .16em); }
.familiar-runtime > header { margin-bottom: 26px; }
.familiar-runtime__under { max-width: 1100px; margin: 0 auto; padding: var(--nk-s-6); }
</style>
