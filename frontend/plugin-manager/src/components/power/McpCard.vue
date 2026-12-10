<template>
  <SettingCard :id="cardElementId('tools')" v-loading="loading && !view" :title="w('cards.tools')" :hint="w('tools.hint')" class="mcp-tools">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="mcp-error" />
    <template v-if="view">
      <el-alert
        v-if="view.unreadable" :title="t('power.runtime.permissions.unreadable')" type="warning" :closable="false" show-icon
        class="block" data-testid="mcp-unreadable"
      />
      <!-- Why there is no tool to use, when that is not because no server is connected. -->
      <p v-if="notice" class="notice" data-testid="mcp-notice"><StateDot kind="off">{{ notice }}</StateDot></p>

      <SettingRow :name="t('power.mcp.shared')" :hint="t('power.mcp.sharedHint', { mode: modeName(view.category.auto) })">
        <el-select
          class="choice" :class="{ 'choice--deny': view.category.mode === 'deny' }" :model-value="view.category.mode" :disabled="locked"
          :aria-label="t('power.mcp.shared')" data-server="" @change="(mode: PermissionMode) => change(null, mode)"
        >
          <el-option v-for="mode in MODES" :key="mode" :value="mode" :label="modeName(mode)" />
        </el-select>
      </SettingRow>

      <p v-if="!view.servers.length && !notice" class="none" data-testid="mcp-empty">{{ t('power.mcp.empty') }}</p>
      <SettingRow v-for="server in view.servers" :key="server.server" :data-mcp="server.server">
        <template #name>
          <span>{{ server.server }}</span>
          <!-- What the tools are: listed here until the developer center's page for the servers has them. -->
          <button v-if="server.tools.length" type="button" class="list" :aria-expanded="listed.has(server.server)" :data-mcp-list="server.server" @click="list(server.server)">
            {{ t('power.mcp.tools', { count: server.tools.length }) }}
          </button>
        </template>
        <template v-if="server.mode === 'auto' || server.effective === 'deny'" #hint>
          <template v-if="server.mode === 'auto'">{{ t('power.mcp.follows', { mode: modeName(server.effective) }) }}</template>
          <template v-if="server.mode === 'auto' && server.effective === 'deny'"> · </template>
          <template v-if="server.effective === 'deny'">{{ t('power.mcp.denied') }}</template>
        </template>
        <template #below>
          <ul v-if="server.tools.length" class="tools" :hidden="!listed.has(server.server)">
            <li v-for="tool in server.tools" :key="tool.id"><code>{{ tool.name }}</code><span>{{ tool.description }}</span></li>
          </ul>
        </template>
        <el-select
          class="choice" :class="{ 'choice--deny': server.mode === 'deny' }" :model-value="server.mode" :disabled="locked" :aria-label="server.server"
          :data-server="server.server" @change="(mode: PermissionMode) => change(server.server, mode)"
        >
          <el-option value="auto" :label="t('power.mcp.followShared')" />
          <el-option v-for="mode in OWN_MODES" :key="mode" :value="mode" :label="modeName(mode)" />
        </el-select>
      </SettingRow>
    </template>
    <!-- The servers are connected, switched and removed in the plugin that holds the connections. -->
    <template #foot>
      <router-link class="link" :to="`/plugins/${ADAPTER}`" data-testid="mcp-configure">{{ t('power.mcp.configure') }}</router-link>
    </template>
  </SettingCard>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getMcp, setMcpPermission } from '@/api/console'
import type { McpView, PermissionMode } from '@/api/console'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import StateDot from '@/components/console/StateDot.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import { describeConsoleError } from './powerFormat'

/**
 * The MCP tools the familiars can use, by server, and how each server is
 * treated. The servers themselves are connected in the MCP adapter plugin;
 * this card keeps no second list of them.
 */
const MODES: PermissionMode[] = ['auto', 'first_ask', 'always_ask', 'allow', 'deny']
const OWN_MODES = MODES.filter(mode => mode !== 'auto')
const ADAPTER = 'mcp_adapter'
const { t, te } = useI18n()
const { w } = useSettingsWords()
const view = ref<McpView | null>(null)
const loading = ref(true)
const saving = ref(false)
const error = ref('')

/** Servers whose tools are listed under them. */
const listed = reactive(new Set<string>())
function list(server: string) {
  if (!listed.delete(server)) listed.add(server)
}

const locked = computed(() => saving.value || Boolean(view.value?.unreadable))
const modeName = (mode: string) => t(`power.runtime.permissions.modes.${mode}`)
/** Why no tool is listed, when that is not because no server is connected. */
const notice = computed(() => {
  const now = view.value
  if (!now) return ''
  if (!now.plugins_on) return t('power.mcp.pluginsOff')
  if (now.adapter === 'missing') return t('power.mcp.adapterMissing')
  if (now.adapter === 'stopped') return t('power.mcp.adapterStopped')
  return ''
})

async function load() {
  loading.value = true
  try {
    view.value = await getMcp()
    error.value = ''
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    loading.value = false
  }
}

async function change(server: string | null, mode: PermissionMode) {
  if (!view.value) return
  saving.value = true
  try {
    view.value = await setMcpPermission(server, mode, view.value.version)
    error.value = ''
  } catch (failure) {
    const why = describeConsoleError(failure, t, te)
    // Changed elsewhere meanwhile, not taken, or never reached the service: shown as it is set
    // now and not as it was picked, with why still said.
    await load()
    error.value = why
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.block { margin: 8px 0; }
.notice { margin: 0; padding: var(--nk-s-2) 0 var(--nk-s-3); }
.notice :deep(.state-dot) { white-space: normal; }
.notice + .setting-row { border-top: 1px solid var(--nk-line); }
.none { margin: 0; padding: var(--nk-s-4) 0 var(--nk-s-2); border-top: 1px solid var(--nk-line); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.choice { width: 188px; }
.choice:not(:lang(zh)):not(:lang(ja)):not(:lang(ko)) { width: 232px; }
.choice--deny :deep(.el-select__selected-item) { color: var(--nk-danger); }
.list { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); border-radius: var(--nk-r-mark); }
.list:hover { text-decoration: underline; text-underline-offset: 3px; }
.list:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; }
.tools { margin: 8px 0 0; padding: 0 0 0 var(--nk-s-3); list-style: none; box-shadow: inset 1.5px 0 0 var(--nk-line); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.tools[hidden] { display: none; }
.tools li { display: flex; flex-wrap: wrap; gap: 2px 12px; padding: 3px 0; }
.tools code { font-family: var(--nk-font-mono); letter-spacing: 0; color: var(--nk-ink); overflow-wrap: anywhere; }
.link { color: var(--nk-primary-ink); text-underline-offset: 3px; }
</style>
