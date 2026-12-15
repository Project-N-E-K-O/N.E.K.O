<template>
  <el-dialog
    :model-value="true"
    :title="[issue.context.name, issue.context.toVersion && 'v' + issue.context.toVersion].filter(Boolean).join(' ')"
    width="min(440px, calc(100vw - 32px))"
    append-to-body
    align-center
    :show-close="!busy"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    @update:model-value="emit('dismiss')"
  >
    <el-alert :type="issue.pending ? 'warning' : 'error'" :title="issue.message" :closable="false" show-icon />
    <template #footer>
      <el-button :disabled="busy" @click="emit('dismiss')">{{ t('common.close') }}</el-button>
      <el-button v-if="issue.manualUrl" :disabled="busy" @click="openExternalUrl(issue.manualUrl)">
        {{ t('market.manualDownload') }}
      </el-button>
      <el-button v-if="issue.pending" type="primary" :loading="busy" @click="emit('check')">
        {{ t('market.checkSubmission') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { MarketInstallContext } from '@/stores/marketInstallTask'
import { openExternalUrl } from '@/utils/openExternal'

const { t } = useI18n()
defineProps<{
  issue: { context: MarketInstallContext; message: string; pending?: unknown; manualUrl?: string }
  busy: boolean
}>()
const emit = defineEmits<{ dismiss: []; check: [] }>()
</script>
