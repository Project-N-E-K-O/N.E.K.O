<template>
  <div
    class="field-actions"
    :class="{ 'has-direct-actions': inline && (canUndo || canRestore || canDelete) }"
  >
    <template v-if="inline">
      <el-button
        v-if="canUndo"
        size="small"
        text
        :title="t('plugins.configUi.undoField')"
        :aria-label="t('plugins.configUi.undoField')"
        @click="emit('command', 'undo')"
        >{{ t('plugins.configUi.undoShort') }}</el-button
      >
      <el-button
        v-if="canRestore"
        size="small"
        text
        :title="restoreLabel"
        :aria-label="restoreLabel"
        @click="emit('command', 'reset')"
        >{{ t('plugins.configUi.restoreInheritance') }}</el-button
      >
      <el-button
        v-if="canDelete"
        size="small"
        text
        type="danger"
        @click="emit('command', 'delete')"
        >{{ t('common.delete') }}</el-button
      >
    </template>
    <el-dropdown
      class="more-actions"
      trigger="click"
      :persistent="false"
      @command="(command: string) => emit('command', command)"
    >
      <el-button
        size="small"
        :icon="MoreIcon"
        :aria-label="t('plugins.configUi.fieldActions', { path })"
      />
      <template #dropdown
        ><el-dropdown-menu>
          <el-dropdown-item disabled>{{ type }}</el-dropdown-item>
          <template v-if="!inline">
            <el-dropdown-item v-if="canUndo" command="undo">{{
              t('plugins.configUi.undoField')
            }}</el-dropdown-item>
            <el-dropdown-item v-if="canRestore" command="reset">{{
              restoreLabel
            }}</el-dropdown-item>
            <el-dropdown-item v-if="canDelete" command="delete">{{
              t('common.delete')
            }}</el-dropdown-item>
          </template>
          <el-dropdown-item command="copy">{{ t('plugins.configUi.copyPath') }}</el-dropdown-item>
        </el-dropdown-menu></template
      >
    </el-dropdown>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useConfigEditorI18n } from '@/composables/useConfigEditorI18n'
import { iconMore } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { configValueText } from '@/utils/configEditor'
const MoreIcon = nekoElIcon(iconMore)

const props = defineProps<{
  path: string
  type: string
  inline?: boolean
  canUndo?: boolean
  canRestore?: boolean
  // Restore and delete can both apply: inside a replacement table, restoring writes the
  // base value back while deleting leaves the field out of the effective table.
  canDelete?: boolean
  baseline?: any
}>()
const emit = defineEmits<{ (e: 'command', command: string): void }>()
const { t } = useConfigEditorI18n()
const restoreLabel = computed(() =>
  t('plugins.configUi.restoreValue', { value: configValueText(props.baseline) })
)
</script>

<style scoped>
.field-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  flex: 0 0 auto;
}
.field-actions .el-button + .el-button {
  margin-left: 0;
}
.field-actions .el-button {
  font-size: var(--nk-fs-xs);
}
.more-actions :deep(.el-button) {
  padding: 6px;
  width: 28px;
  min-height: 28px;
}
.more-actions {
  opacity: 0;
  transition: opacity var(--nk-t-fast) var(--nk-ease);
}
.field-actions:hover .more-actions,
.field-actions:focus-within .more-actions {
  opacity: 1;
}
@media (hover: none) {
  .more-actions {
    opacity: 1;
  }
}
@media (prefers-reduced-motion: reduce) {
  .more-actions {
    transition: none;
  }
}
</style>
