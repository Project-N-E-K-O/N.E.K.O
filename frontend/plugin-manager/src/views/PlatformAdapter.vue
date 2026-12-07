<template>
  <section class="adapter-page">
    <router-link to="/adapters">{{ t('title') }}</router-link>
    <h1>{{ status?.name || route.params.platformId }}</h1>
    <p v-if="status">{{ status.description }}</p>
    <el-alert v-if="error" :title="t('statusError')" type="warning" :closable="false" />
    <template v-if="status">
      <p role="status">{{ t(status.status_error ? 'unknown' : status.state === 'error' ? 'failed' : status.state) }}</p>
      <p>{{ t('genericSetup') }}</p>
      <el-button :disabled="busy || status.status_error || !status.configured" @click="control('start')">{{ t('connect') }}</el-button>
      <el-button :disabled="busy" @click="control('stop')">{{ t('disconnect') }}</el-button>
    </template>
    <el-button :loading="busy" @click="load">{{ t('refresh') }}</el-button>
  </section>
</template>
<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getPlatformAdapter, controlPlatformAdapter, type PlatformAdapterStatus } from '@/api/platformAdapters'
import { platformAdapterMessages } from './platformAdapterMessages'
const route = useRoute()
const { t } = useI18n({ useScope: 'local', messages: platformAdapterMessages, fallbackLocale: 'en-US' })
const status = ref<PlatformAdapterStatus>()
const error = ref(false)
const busy = ref(false)
let generation = 0
async function run(action?: 'start' | 'stop') {
  const current = ++generation
  const id = String(route.params.platformId)
  busy.value = true
  error.value = false
  try {
    const result = action ? await controlPlatformAdapter(id, action) : await getPlatformAdapter(id)
    if (current === generation) status.value = result
  } catch {
    if (current === generation) {
      error.value = true
      if (status.value) status.value = { ...status.value, state: 'unknown', status_error: true }
    }
  } finally {
    if (current === generation) busy.value = false
  }
}
const load = () => run()
const control = (action: 'start' | 'stop') => run(action)
watch(() => route.params.platformId, () => { status.value = undefined; void load() }, { immediate: true })
onUnmounted(() => { generation++ })
</script>
<style scoped>
.adapter-page { max-width: 960px; margin: auto; padding: 28px; overflow-wrap: anywhere; }
</style>
