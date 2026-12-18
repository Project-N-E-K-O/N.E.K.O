<template>
  <figure class="authoring-guide-command">
    <figcaption v-if="label" class="authoring-small authoring-muted">{{ label }}</figcaption>
    <div class="authoring-guide-command__row">
      <code>{{ command }}</code>
      <el-button size="small" :icon="copied ? CheckIcon : CopyIcon" @click="copy">
        {{ copied ? guide.labels.copied : guide.labels.copy }}
      </el-button>
    </div>
    <p v-if="note" class="authoring-small authoring-muted authoring-guide-command__note">{{ note }}</p>
  </figure>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { iconCheck, iconCopy } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { publishGuide } from '@/components/authoring/publishGuide'
const CheckIcon = nekoElIcon(iconCheck)
const CopyIcon = nekoElIcon(iconCopy)

/** One command to run in a terminal, with a copy button. */
const props = defineProps<{ command: string; label?: string; note?: string }>()
const { locale } = useI18n()
const guide = computed(() => publishGuide(locale.value))
const copied = ref(false)
let reset: ReturnType<typeof setTimeout> | undefined
onUnmounted(() => clearTimeout(reset))

async function copy() {
  try {
    await navigator.clipboard.writeText(props.command)
    copied.value = true
    clearTimeout(reset)
    reset = setTimeout(() => (copied.value = false), 1600)
  } catch {
    ElMessage.error(guide.value.labels.copyFailed)
  }
}
</script>

<style scoped>
.authoring-guide-command {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.authoring-guide-command__row {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: 6px 8px 6px var(--nk-s-3);
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-solid);
  border: 1px solid var(--nk-card-edge);
}

.authoring-guide-command__row :deep(.el-button) {
  flex-shrink: 0;
}

.authoring-guide-command__note {
  margin: 0;
  overflow-wrap: anywhere;
}

.authoring-guide-command__row code {
  flex: 1;
  min-width: 0;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  line-height: 1.6;
  letter-spacing: 0;
  color: var(--nk-ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
