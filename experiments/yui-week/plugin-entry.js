// In this frame only two routes exist. All of the controls are rendered by
// the plugin manager's own Vue components. No desktop bridge is installed.
import 'virtual:neko-ui-core.css';
import '@/assets/main.css';
import 'virtual:neko-ui-icon-motion.css';
import { createApp, h, nextTick } from 'vue';
import { createPinia } from 'pinia';
import { createMemoryHistory, createRouter, RouterView } from 'vue-router';
import { initNkInteractionFlash } from '@/motion/nkFlash';
import { i18n, initializeLocale, ensurePluginConsentMessages, elementLocale } from '@/i18n';
import { ElConfigProvider } from 'element-plus';
import { usePluginStore } from '@/stores/plugin';
import request from '@/utils/request';
import AppLayout from '@/components/layout/AppLayout.vue';
import PowerHome from '@/views/PowerHome.vue';
import PluginList from '@/views/PluginList.vue';

const copy=__WEEK_COPY__;
const samples = [
  { id: 'water_reminder', name:copy.water, description:copy.waterDescription },
  { id: 'daily_helper', name:copy.helper, description:copy.helperDescription },
].map(data => ({
  ...data, type: 'plugin', version: '1.0.0', auto_start: false,
  entry_count: 0, entries: [], dependencies: [], status: 'stopped'
}));

const data = {
  '/console/switches': { switches: { enabled: false, gate: { ready: true } } },
  '/console/board': { revision: '0', projects: [], loose: [], channels: [] },
  '/console/timeline/start': { after: '0', latest: '0', before: 0, scene: [] },
  '/console/timeline': { entries: [], next: '0', more: false, latest: '0' },
  '/plugin/metrics': { global: null },
  '/plugin-permissions/pending': { plugin_ids: [], items: [] },
  '/plugins': { plugins: samples, message: '' },
  '/plugin/status': { plugins: Object.fromEntries(samples.map(item => [item.id, { plugin_id: item.id, status: 'stopped' }])) }
};
request.defaults.adapter = async config => {
  const url = config.url.split('?')[0];
  if (config.method !== 'get') throw new Error('Read-only tutorial');
  if (!(url in data)) console.debug('Tutorial: no sample for', url);
  return { data: data[url] || {}, config, status: 200, headers: {}, statusText: 'OK' };
};
const router = createRouter({
  history: createMemoryHistory(),
  routes: [{ path: '/', component: AppLayout, children: [
    { path: '', name: 'Home', component: PowerHome, meta: { section: 'familiars' } },
    { path: 'plugins', name: 'PluginList', component: PluginList, meta: { section: 'plugins' } },
  ] }],
});
initNkInteractionFlash();
const app = createApp({render: () => h(ElConfigProvider,{locale:elementLocale.value},() => h(RouterView))});
app.use(createPinia());
// Do not ask the local plugin service to rescan the installed plugins.
// This is the same short path it returns for an already-synced registry.
usePluginStore().ensurePluginListRegistrySynced = async () => null;
app.use(router);
app.use(i18n);
window.weekPluginReady = Promise.all([router.isReady(),initializeLocale()]).then(async () => {
  if (i18n.global.locale.value!==document.documentElement.lang) throw new Error(copy.powerError);
  await ensurePluginConsentMessages();
  app.mount('#app');
  await nextTick();
  return {
    path: () => router.currentRoute.value.path,
    destroy: () => app.unmount(),
  };
});
