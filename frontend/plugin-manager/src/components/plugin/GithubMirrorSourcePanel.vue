<template>
  <section class="mirror-source-panel nk-card" data-yui-guide-id="github-mirror-source-panel">
    <header class="mirror-source-panel__header">
      <div class="mirror-source-panel__copy">
        <div class="mirror-source-panel__title">
          <el-icon><Connection /></el-icon>
          <span class="nk-capbox">{{ t('mirrorSource.title') }}</span>
        </div>
        <p class="mirror-source-panel__desc">{{ t('mirrorSource.description') }}</p>
      </div>
      <el-button text circle :aria-label="t('mirrorSource.close')" @click="$emit('close')">
        <el-icon><Close /></el-icon>
      </el-button>
    </header>

    <div class="mirror-source-panel__content">
      <el-form label-position="top" class="mirror-source-panel__form">
        <el-form-item :label="t('mirrorSource.sourceMode')">
          <el-select :model-value="mode" @update:model-value="setModeFromSelect">
            <el-option :label="t('mirrorSource.modeDirect')" value="direct" />
            <el-option :label="t('mirrorSource.auto')" value="auto" />
            <el-option :label="t('mirrorSource.specified')" value="specified" />
          </el-select>
        </el-form-item>

        <el-form-item v-if="mode === 'auto'" :label="t('mirrorSource.source')">
          <el-input :model-value="t('mirrorSource.autoPending')" readonly />
        </el-form-item>

        <template v-if="mode === 'specified'">
          <el-form-item :label="t('mirrorSource.githubSource')">
            <el-select :model-value="specifiedSourceId" @update:model-value="setSpecifiedSourceFromSelect">
              <el-option
                v-for="item in sources"
                :key="item.id"
                :label="item.label"
                :value="item.id"
              />
            </el-select>
          </el-form-item>

          <el-form-item :label="t('mirrorSource.pypiSource')">
            <el-select :model-value="specifiedPypiSourceId" @update:model-value="setSpecifiedPypiSourceFromSelect">
              <el-option :label="t('mirrorSource.pypiAuto')" :value="pypiAutoSourceId" />
              <el-option
                v-for="item in pypiSources"
                :key="item.id"
                :label="item.label"
                :value="item.id"
              />
            </el-select>
          </el-form-item>
        </template>

        <el-button
          v-if="mode === 'auto'"
          :loading="resetting"
          @click="resetHistory"
        >
          {{ t('mirrorSource.resetHistory') }}
        </el-button>
      </el-form>

      <el-alert v-if="saveFailed" type="error" :closable="false" :title="t('mirrorSource.saveFailed')" />

      <div class="mirror-source-panel__notes">
        <p>{{ t('mirrorSource.notice') }}</p>
        <p>{{ t('mirrorSource.preferenceNotice') }}</p>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { Close, Connection } from '@element-plus/icons-vue'
import { useGithubMirrorSource, type GithubMirrorMode } from '@/composables/useGithubMirrorSource'

defineEmits<{ close: [] }>()
const { t } = useI18n()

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

function setModeFromSelect(value: string | number | boolean | undefined) {
  if (value === 'direct' || value === 'auto' || value === 'specified') {
    setMode(value as GithubMirrorMode)
  }
}

function setSpecifiedSourceFromSelect(value: string | number | boolean | undefined) {
  const source = sources.find((item) => item.id === value)
  if (source) setSpecifiedSourceId(source.id)
}

function setSpecifiedPypiSourceFromSelect(value: string | number | boolean | undefined) {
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
.mirror-source-panel {
  padding: var(--nk-s-5);
  border: 0;
  border-radius: var(--nk-r-card);
  background: var(--nk-card);
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.mirror-source-panel__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--nk-s-3);
  padding-bottom: var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
}

.mirror-source-panel__copy {
  min-width: 0;
}

.mirror-source-panel__title {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  color: var(--nk-ink);
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
}

.mirror-source-panel__title .el-icon {
  color: var(--nk-primary-ink);
}

.mirror-source-panel__desc {
  max-width: 410px;
  margin: 6px 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.5;
}

.mirror-source-panel__content {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  padding-top: var(--nk-s-4);
}

.mirror-source-panel__form :deep(.el-form-item__label) {
  color: var(--nk-ink-2);
  font-weight: 500;
  font-size: var(--nk-fs-sm);
  letter-spacing: var(--nk-type-hint-track);
}

.mirror-source-panel :deep(.el-select) {
  width: 100%;
}

.mirror-source-panel__notes {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.mirror-source-panel__notes p {
  margin: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  line-height: 1.5;
}
</style>
