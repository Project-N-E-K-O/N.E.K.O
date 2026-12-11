<template>
  <!-- Pick a file to import: in the head, and on a page with no pack yet. The page does the importing. -->
  <span class="knowledge-import">
    <input ref="fileInput" type="file" :accept="IMPORT_TYPES" hidden @change="onPicked" />
    <el-button
      :type="primary ? 'primary' : 'default'"
      :loading="knowledgeView.importing"
      :disabled="!knowledgeView.ready"
      :title="t('knowledge.importHint')"
      @click="fileInput?.click()"
    >
      {{ t('knowledge.importPack') }}
    </el-button>
  </span>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { IMPORT_TYPES, knowledgeHead, knowledgeView } from './knowledgeView'

withDefaults(defineProps<{ primary?: boolean }>(), { primary: false })
const { t } = useI18n()
const fileInput = ref<HTMLInputElement | null>(null)

function onPicked(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  // Picking the same file again is a change too.
  input.value = ''
  if (file) knowledgeHead.importFile(file)
}
</script>

<style scoped>
.knowledge-import { display: inline-flex; }
</style>
