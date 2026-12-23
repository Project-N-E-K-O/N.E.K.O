<template>
  <el-dialog :model-value="modelValue" :title="t('kinds.page.addSecond.title')" width="480px" append-to-body @update:model-value="emit('update:modelValue', $event)">
    <ul class="again"><li v-for="point in 3" :key="point"><i class="nk-star" />{{ t(`kinds.page.addSecond.points.${point - 1}`) }}</li></ul>
    <p class="again__risk"><NekoIcon :icon="iconInfo" :size="16" /><span>{{ t('kinds.page.risk') }}</span></p>
    <template #footer>
      <el-button text @click="emit('update:modelValue', false)">{{ t('kinds.page.addSecond.cancel') }}</el-button>
      <el-button type="primary" round data-testid="account-add-go" @click="emit('go')">{{ t('kinds.page.addSecond.go') }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { iconInfo } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useWords } from '../words'

/** Said once, before a second sign-in of the same kind: what it does and does not do. */
defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [open: boolean]; go: [] }>()
const { t } = useWords()
</script>

<style scoped>
.again { display: grid; row-gap: 14px; margin: 4px 0 0; padding: 0; list-style: none; }
.again li { display: grid; grid-template-columns: 14px minmax(0, 1fr); column-gap: 14px; align-items: start; color: var(--nk-ink); font: var(--nk-fw-text) var(--nk-fs-md)/1.6 var(--nk-font); letter-spacing: calc(var(--nk-ls) * .04em); }
.again .nk-star { width: 13px; height: 13px; margin-top: 6px; color: var(--nk-primary); }
.again__risk { display: flex; align-items: center; gap: 10px; margin: 20px 0 0; padding: 12px 16px; border-radius: var(--nk-r-ctl); background: var(--nk-warn-soft); color: var(--nk-warn); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
</style>
