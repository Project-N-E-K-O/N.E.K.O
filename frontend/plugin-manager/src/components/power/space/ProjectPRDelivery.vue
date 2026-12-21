<template>
  <div class="project-delivery space-kv__row">
    <dt class="space-kv__key">{{ t('power.space.prDelivery.label') }}</dt>
    <dd class="space-kv__val">
      <span class="delivery-mode">{{ t(project.pr_delivery ? 'power.space.prDelivery.pr' : 'power.space.prDelivery.files') }}</span>
      <span v-if="deliveryTarget" class="delivery-target">{{ deliveryTarget }}</span>
    </dd>
    <div class="space-kv__act">
      <el-button size="small" :disabled="saving" data-testid="project-delivery-edit" @click="open">
        {{ t('power.space.prDelivery.change') }}
      </el-button>
    </div>
  </div>
  <el-dialog v-model="editing" :title="t('power.space.prDelivery.label')" width="480px" append-to-body>
    <el-form label-position="top" @submit.prevent="save">
      <el-radio-group v-model="mode" class="delivery-radios" :aria-label="t('power.space.prDelivery.label')">
        <el-radio value="files" data-testid="project-delivery-files">{{ t('power.space.prDelivery.files') }}</el-radio>
        <el-radio value="pr" data-testid="project-delivery-pr">{{ t('power.space.prDelivery.pr') }}</el-radio>
      </el-radio-group>
      <p class="delivery-hint">{{ t('power.space.prDelivery.oneTaskHint') }}</p>
      <template v-if="mode === 'pr'">
        <p class="delivery-hint">{{ t('power.space.prDelivery.hint') }}</p>
        <el-form-item :label="t('power.space.prDelivery.remote')">
          <el-input v-model="remote" class="mono-input" placeholder="origin" data-testid="project-delivery-remote" />
        </el-form-item>
        <el-form-item :label="t('power.space.prDelivery.baseBranch')">
          <el-input v-model="base" class="mono-input" :placeholder="t('power.space.prDelivery.defaultBranch')" data-testid="project-delivery-base" />
        </el-form-item>
      </template>
    </el-form>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <template #footer>
      <el-button text :disabled="saving" @click="editing = false">{{ t('common.cancel') }}</el-button>
      <el-button type="primary" :loading="saving" data-testid="project-delivery-save" @click="save">
        {{ t('power.space.workdirSave') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { ProjectPRDelivery, SpaceProject } from '@/api/console'
import { describeConsoleError } from '../powerFormat'

const props = defineProps<{
  project: SpaceProject
  saving: boolean
  saveDelivery: (name: string, delivery: ProjectPRDelivery | null) => Promise<void>
}>()
const { t, te } = useI18n()
const editing = ref(false)
const mode = ref<'files' | 'pr'>('files')
const remote = ref('origin')
const base = ref('')
const error = ref('')

const deliveryTarget = computed(() => {
  const delivery = props.project.pr_delivery
  if (!delivery) return ''
  return [delivery.remote || 'origin', delivery.base_branch].filter(Boolean).join(' / ')
})

function open() {
  const delivery = props.project.pr_delivery
  mode.value = delivery ? 'pr' : 'files'
  remote.value = delivery?.remote ?? 'origin'
  base.value = delivery?.base_branch ?? ''
  error.value = ''
  editing.value = true
}

async function save() {
  if (props.saving) return
  error.value = ''
  try {
    const delivery = mode.value === 'pr' ? { remote: remote.value.trim(), base_branch: base.value.trim() || null } : null
    await props.saveDelivery(props.project.name, delivery)
    editing.value = false
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  }
}
</script>

<style scoped>
.project-delivery {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2) var(--nk-s-4);
  padding: var(--nk-s-3) 0 0;
  margin-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.space-kv__key {
  min-width: 84px;
  flex: none;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.space-kv__val {
  flex: 1 1 180px;
  min-width: 0;
  margin: 0;
  display: inline-flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--nk-s-1) var(--nk-s-2);
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.space-kv__act {
  flex-shrink: 0;
  margin-inline-start: auto;
}

.delivery-target {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.delivery-target::before {
  content: "·";
  margin-right: var(--nk-s-2);
  color: var(--nk-ink-3);
}

.delivery-radios {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-3);
  margin-bottom: var(--nk-s-3);
}

.delivery-hint {
  margin: 0 0 var(--nk-s-3);
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
}

.mono-input :deep(.el-input__inner) {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}
</style>
