<template>
  <div class="empty-state">
    <el-empty :description="computedDescription" :image-size="imageSize">
      <template v-if="icon" #image>
        <NekoIcon :icon="icon" :size="iconSize" class="empty-state__icon" />
      </template>
      <template v-if="$slots.default" #default>
        <slot></slot>
      </template>
    </el-empty>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { NekoIconDef } from 'virtual:neko-icons'
import NekoIcon from './NekoIcon.vue'

const { t } = useI18n()

interface Props {
  description?: string
  /** An entry icon from the registry (`import { iconFolderEntry } from 'virtual:neko-icons'`). */
  icon?: NekoIconDef
  iconSize?: number
  imageSize?: number
}

const props = withDefaults(defineProps<Props>(), {
  icon: undefined,
  iconSize: 48,
  imageSize: 120
})

const computedDescription = computed(() => props.description || t('common.noData'))
</script>

<style scoped>
.empty-state {
  padding: var(--nk-s-10) var(--nk-s-5);
}

.empty-state :deep(.el-empty__description p) {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}

.empty-state__icon {
  color: var(--nk-ink-3);
}
/* The image box is as big as the icon: the icon sits in its middle, over the words. */
.empty-state :deep(.el-empty__image:has(> .empty-state__icon)) {
  display: grid;
  place-items: center;
  width: auto !important;
}
</style>

