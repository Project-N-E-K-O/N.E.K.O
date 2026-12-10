<template>
  <SettingCard :id="cardElementId('mirrors')" :title="w('cards.mirrors')" :hint="w('mirrors.hint')" data-yui-guide-id="github-mirror-source-panel">
    <el-alert v-if="saveFailed" type="error" :closable="false" show-icon :title="t('mirrorSource.saveFailed')" class="block" data-testid="mirrors-error" />

    <SettingRow :name="t('mirrorSource.sourceMode')" :hint="mode === 'auto' ? t('mirrorSource.autoPending') : ''">
      <template v-if="mode === 'auto'" #below>
        <el-button class="after" size="small" :loading="resetting" data-testid="mirrors-reset" @click="resetHistory">{{ t('mirrorSource.resetHistory') }}</el-button>
      </template>
      <el-select class="pick" :model-value="mode" :aria-label="t('mirrorSource.sourceMode')" data-testid="mirrors-mode" @update:model-value="chooseMode">
        <el-option :label="t('mirrorSource.modeDirect')" value="direct" />
        <el-option :label="t('mirrorSource.auto')" value="auto" />
        <el-option :label="t('mirrorSource.specified')" value="specified" />
      </el-select>
    </SettingRow>
    <div v-if="mode === 'specified'" class="sub">
      <SettingRow compact :name="t('mirrorSource.githubSource')">
        <el-select class="pick" :model-value="specifiedSourceId" :aria-label="t('mirrorSource.githubSource')" data-testid="mirrors-github" @update:model-value="chooseGithub">
          <el-option v-for="item in sources" :key="item.id" :label="item.label" :value="item.id" />
        </el-select>
      </SettingRow>
      <SettingRow compact :name="t('mirrorSource.pypiSource')">
        <el-select class="pick" :model-value="specifiedPypiSourceId" :aria-label="t('mirrorSource.pypiSource')" data-testid="mirrors-pypi" @update:model-value="choosePypi">
          <el-option :label="t('mirrorSource.pypiAuto')" :value="pypiAutoSourceId" />
          <el-option v-for="item in pypiSources" :key="item.id" :label="item.label" :value="item.id" />
        </el-select>
      </SettingRow>
    </div>
    <template #foot>{{ t('mirrorSource.notice') }}<br>{{ t('mirrorSource.preferenceNotice') }}</template>
  </SettingCard>
</template>

<script setup lang="ts">
/** Where the market's plugins, the tools of plugins and what they depend on are downloaded from. */
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { useGithubMirrorSource } from '@/composables/useGithubMirrorSource'
import { cardElementId } from './cards'
import { useSettingsWords } from './words'

const { t } = useI18n()
const { w } = useSettingsWords()
const {
  mode,
  specifiedSourceId,
  specifiedPypiSourceId,
  sources,
  pypiSources,
  pypiAutoSourceId,
  saveFailed,
  setMode,
  setSpecifiedSourceId,
  setSpecifiedPypiSourceId,
  ensureDownloadPreferences,
  resetDownloadHistory,
} = useGithubMirrorSource()
const resetting = ref(false)

function chooseMode(value: unknown) {
  if (value === 'direct' || value === 'auto' || value === 'specified') setMode(value)
}

function chooseGithub(value: unknown) {
  const source = sources.find((item) => item.id === value)
  if (source) setSpecifiedSourceId(source.id)
}

function choosePypi(value: unknown) {
  if (value === pypiAutoSourceId) {
    setSpecifiedPypiSourceId(pypiAutoSourceId)
    return
  }
  const source = pypiSources.find((item) => item.id === value)
  if (source) setSpecifiedPypiSourceId(source.id)
}

async function resetHistory() {
  resetting.value = true
  try {
    await resetDownloadHistory()
    ElMessage.success(t('mirrorSource.resetSuccess'))
  } catch {
    ElMessage.error(t('mirrorSource.resetFailed'))
  } finally {
    resetting.value = false
  }
}

onMounted(() => {
  ensureDownloadPreferences().catch(() => {
    ElMessage.error(t('mirrorSource.saveFailed'))
  })
})
</script>

<style scoped>
.block { margin: 8px 0; }
.pick { width: 240px; }
.after { margin-top: 10px; }
.sub { margin: 0 0 var(--nk-s-3) var(--nk-s-6); padding-inline-start: var(--nk-s-5); box-shadow: inset 1.5px 0 0 var(--nk-line); }
</style>
