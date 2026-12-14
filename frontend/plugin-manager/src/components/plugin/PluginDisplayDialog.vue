<template>
  <el-dialog
    :model-value="visible"
    modal-class="plugin-display-overlay"
    :title="
      t(`plugins.display.${confirmation?.mode === 'fullscreen' ? 'fullscreenTitle' : 'focusTitle'}`)
    "
    :append-to="appendTarget"
    append-to-body
    :close-on-click-modal="false"
    :close-on-press-escape="!applying"
    :show-close="!applying"
    width="min(440px, calc(100vw - 32px))"
    @update:model-value="onVisibilityChange"
  >
    <p class="display-dialog__body">
      {{
        t(
          `plugins.display.${confirmation?.mode === 'fullscreen' ? 'fullscreenBody' : 'focusBody'}`,
          { plugin: confirmation?.pluginName }
        )
      }}
    </p>
    <template #footer>
      <el-button text :disabled="applying" data-testid="display-cancel" @click="decline">{{
        t('common.cancel')
      }}</el-button>
      <el-button type="primary" :loading="applying" data-testid="display-confirm" @click="confirm">
        {{
          t(
            `plugins.display.${confirmation?.mode === 'fullscreen' ? 'enterFullscreen' : 'enterFocus'}`
          )
        }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { usePluginDisplayDialog } from '@/composables/usePluginDisplayDialog'
const { t } = useI18n()
const { visible, confirmation, applying, appendTarget, confirm, decline } = usePluginDisplayDialog()

function onVisibilityChange(value: boolean) {
  if (!value) decline()
}
</script>

<style>
/* Allow immediate clicks into the plugin iframe (e.g. Exit / Fullscreen) while the display
   confirmation overlay fades out, without letting other dialogs click through on double-click. */
.plugin-display-overlay.dialog-fade-leave-active,
.plugin-display-overlay .el-overlay-dialog.is-closing {
  pointer-events: none;
}
</style>

<style scoped>
.display-dialog__body {
  margin: 0;
  color: var(--nk-ink-2);
  line-height: 1.6;
}
</style>
