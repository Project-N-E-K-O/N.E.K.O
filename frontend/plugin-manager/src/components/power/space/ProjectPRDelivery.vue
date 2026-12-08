<template>
  <div class="project-delivery">
    <dt>{{ t('power.space.prDelivery.label') }}</dt>
    <dd>{{ t(project.pr_delivery ? 'power.space.prDelivery.pr' : 'power.space.prDelivery.files') }}</dd>
    <el-button size="small" data-testid="project-delivery-edit" @click="open">
      {{ t('power.space.prDelivery.change') }}
    </el-button>
  </div>
  <el-dialog v-model="editing" :title="t('power.space.prDelivery.label')" width="480px" append-to-body>
    <el-form label-position="top" @submit.prevent="save">
      <el-radio-group v-model="mode" :aria-label="t('power.space.prDelivery.label')">
        <el-radio value="files" data-testid="project-delivery-files">{{ t('power.space.prDelivery.files') }}</el-radio>
        <el-radio value="pr" data-testid="project-delivery-pr">{{ t('power.space.prDelivery.pr') }}</el-radio>
      </el-radio-group>
      <template v-if="mode === 'pr'">
        <p class="delivery-hint">{{ t('power.space.prDelivery.hint') }}</p>
        <el-form-item :label="t('power.space.prDelivery.remote')">
          <el-input v-model="remote" placeholder="origin" data-testid="project-delivery-remote" />
        </el-form-item>
        <el-form-item :label="t('power.space.prDelivery.baseBranch')">
          <el-input v-model="base" :placeholder="t('power.space.prDelivery.defaultBranch')" data-testid="project-delivery-base" />
        </el-form-item>
      </template>
    </el-form>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <template #footer>
      <el-button :disabled="saving" @click="editing = false">{{ t('common.cancel') }}</el-button>
      <el-button type="primary" :loading="saving" data-testid="project-delivery-save" @click="save">
        {{ t('power.space.workdirSave') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { setProjectPRDelivery } from '@/api/console'
import type { SpaceProject } from '@/api/console'
import { describeConsoleError } from '../powerFormat'

const props = defineProps<{ project: SpaceProject }>()
const emit = defineEmits<{ saved: [project: SpaceProject] }>()
const { t, te } = useI18n()
const editing = ref(false)
const saving = ref(false)
const mode = ref<'files' | 'pr'>('files')
const remote = ref('origin')
const base = ref('')
const error = ref('')

function open() {
  const delivery = props.project.pr_delivery
  mode.value = delivery ? 'pr' : 'files'
  remote.value = delivery?.remote ?? 'origin'
  base.value = delivery?.base_branch ?? ''
  error.value = ''
  editing.value = true
}

async function save() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  try {
    const delivery = mode.value === 'pr' ? { remote: remote.value.trim(), base_branch: base.value.trim() || null } : null
    const result = await setProjectPRDelivery(props.project.name, delivery)
    emit('saved', result.project)
    editing.value = false
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.project-delivery { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 8px; }
dt, .delivery-hint { color: var(--el-text-color-secondary); }
dd { margin: 0; }
.delivery-hint { margin: 0 0 12px; }
</style>
