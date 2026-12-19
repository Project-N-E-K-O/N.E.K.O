<template>
  <el-dialog
    v-model="visible"
    :title="t(declaration === undefined ? 'pythonPackages.add' : 'pythonPackages.edit')"
    width="min(560px, 94vw)"
    class="authoring-req-dialog"
    :close-on-click-modal="false"
    :close-on-press-escape="!saving"
    :show-close="!saving"
  >
    <form class="python-req-form" @submit.prevent="submit(true)">
      <el-alert
        v-if="editorError || error"
        :title="editorError ? t(`pythonPackages.${editorError}`) : error"
        type="error"
        :closable="false"
        show-icon
      />
      <template v-if="!fullDeclaration">
        <label class="python-req-field" for="python-package-name">
          <span class="python-req-field__label">{{ t('pythonPackages.packageName') }}</span>
          <el-input
            id="python-package-name"
            v-model="packageName"
            class="python-req-mono"
            :placeholder="t('pythonPackages.nameExample')"
            :disabled="saving"
            @paste="pastePackageInput"
            @change="normalizeNameInput"
          />
        </label>
        <label class="python-req-field" for="python-package-version-policy">
          <span class="python-req-field__label">{{ t('pythonPackages.versionChoice') }}</span>
          <el-select
            id="python-package-version-policy"
            v-model="versionPolicy"
            :disabled="saving"
            @change="changeVersionPolicy"
          >
            <el-option value="auto" :label="t('pythonPackages.versionAuto')" />
            <el-option value="exact" :label="t('pythonPackages.versionExact')" />
            <el-option value="custom" :label="t('pythonPackages.versionCustom')" />
          </el-select>
        </label>
        <label
          v-if="versionPolicy === 'exact'"
          class="python-req-field"
          for="python-package-exact-version"
        >
          <span class="python-req-field__label">{{ t('pythonPackages.versionNumber') }}</span>
          <el-input
            id="python-package-exact-version"
            v-model="exactVersion"
            class="python-req-mono"
            :placeholder="t('pythonPackages.versionExample')"
            :disabled="saving"
          />
        </label>
      </template>

      <details
        class="python-req-advanced-disclosure"
        :open="advancedOpen"
        @toggle="advancedOpen = ($event.target as HTMLDetailsElement).open"
      >
        <summary><NekoIcon :icon="iconChevDown" class="fold-chev" />{{ t('pythonPackages.advanced') }}</summary>
        <div class="python-package-advanced">
          <el-checkbox
            v-model="fullDeclaration"
            :disabled="saving"
            @change="changeDeclarationMode"
            >{{ t('pythonPackages.manualDeclaration') }}</el-checkbox
          >
          <template v-if="!fullDeclaration">
            <label
              v-if="versionPolicy === 'custom'"
              class="python-req-field"
              for="python-package-version"
            >
              <span class="python-req-field__label">{{
                t('pythonPackages.versionConstraint')
              }}</span>
              <el-input
                id="python-package-version"
                v-model="packageVersion"
                class="python-req-mono"
                placeholder=">=0.27,<1"
                :disabled="saving"
              />
            </label>
            <label class="python-req-field" for="python-package-extras">
              <span class="python-req-field__label">{{
                t('pythonPackages.optionalFeatures')
              }}</span>
              <el-input
                id="python-package-extras"
                v-model="packageExtras"
                class="python-req-mono"
                placeholder="socks"
                :disabled="saving"
              />
            </label>
            <label class="python-req-field" for="python-package-marker">
              <span class="python-req-field__label">{{ t('pythonPackages.marker') }}</span>
              <el-input
                id="python-package-marker"
                v-model="packageMarker"
                class="python-req-mono"
                :disabled="saving"
              />
            </label>
          </template>
          <label v-else class="python-req-field" for="python-package-requirement">
            <span class="python-req-field__label">{{ t('pythonPackages.declaration') }}</span>
            <el-input
              id="python-package-requirement"
              v-model="rawDeclaration"
              class="python-req-mono"
              maxlength="4096"
              :disabled="saving"
            />
          </label>
        </div>
      </details>

      <p v-if="running" class="python-req-hint">
        {{ t('pythonPackages.stopBeforeInstall') }}
      </p>

      <div class="python-packages-actions">
        <el-button text class="python-packages-actions__cancel" :disabled="saving" @click="visible = false">{{
          t('common.cancel')
        }}</el-button>
        <el-button :disabled="!canSubmit || busy" @click="submit(false)">{{
          t('pythonPackages.saveOnly')
        }}</el-button>
        <el-button
          native-type="submit"
          type="primary"
          :loading="saving"
          :disabled="!canSubmit || !canInstall"
          >{{
            t(
              declaration === undefined ? 'pythonPackages.addInstall' : 'pythonPackages.saveInstall'
            )
          }}</el-button
        >
      </div>
    </form>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { parsePythonPackageInput, pythonVersionPolicy } from '@/utils/pythonPackageInput'

const props = defineProps<{
  declaration?: string
  saving: boolean
  busy: boolean
  canInstall: boolean
  running?: boolean
  error?: string
}>()
const visible = defineModel<boolean>({ required: true })
const emit = defineEmits<{ submit: [requirement: string, install: boolean] }>()
const { t } = useI18n()
const rawDeclaration = ref('')
const fullDeclaration = ref(false)
const packageName = ref('')
const packageVersion = ref('')
const packageExtras = ref('')
const packageMarker = ref('')
const versionPolicy = ref<'auto' | 'exact' | 'custom'>('auto')
const advancedOpen = ref(false)
const editorError = ref('')
const exactVersion = computed({
  get: () => packageVersion.value.replace(/^==/, ''),
  set: (value: string) => {
    packageVersion.value = value.trim() ? `==${value.trim()}` : ''
  },
})
const simpleDeclaration = computed(
  () =>
    packageName.value.trim() +
    (packageExtras.value.trim()
      ? '[' +
        packageExtras.value
          .split(',')
          .map((item) => item.trim())
          .filter(Boolean)
          .join(',') +
        ']'
      : '') +
    packageVersion.value.trim() +
    (packageMarker.value.trim() ? '; ' + packageMarker.value.trim() : '')
)
const editorValue = computed(() =>
  fullDeclaration.value ? rawDeclaration.value : simpleDeclaration.value
)
const canSubmit = computed(
  () =>
    !!editorValue.value.trim() &&
    (fullDeclaration.value ||
      (!!packageName.value.trim() &&
        (versionPolicy.value !== 'exact' || !!exactVersion.value.trim())))
)

watch(
  visible,
  (open) => {
    if (!open) return
    const original = props.declaration ?? ''
    const parsed = parsePythonPackageInput(original)
    fullDeclaration.value = !!original && !parsed
    rawDeclaration.value = original
    packageName.value = parsed?.name ?? ''
    packageVersion.value = parsed?.specifier ?? ''
    packageExtras.value = parsed?.extras ?? ''
    packageMarker.value = parsed?.marker ?? ''
    versionPolicy.value = pythonVersionPolicy(packageVersion.value)
    advancedOpen.value =
      fullDeclaration.value ||
      versionPolicy.value === 'custom' ||
      !!packageExtras.value ||
      !!packageMarker.value
    editorError.value = ''
  },
  { immediate: true }
)
function changeVersionPolicy() {
  packageVersion.value = ''
  if (versionPolicy.value === 'custom') advancedOpen.value = true
}
function normalizeNameInput() {
  const parsed = parsePythonPackageInput(packageName.value)
  if (!parsed) return
  const hasOptions =
    parsed.name !== packageName.value.trim() ||
    !!parsed.specifier ||
    !!parsed.extras ||
    !!parsed.marker
  packageName.value = parsed.name
  if (hasOptions) {
    packageVersion.value = parsed.specifier
    packageExtras.value = parsed.extras
    packageMarker.value = parsed.marker
    versionPolicy.value = pythonVersionPolicy(parsed.specifier)
    if (versionPolicy.value === 'custom' || parsed.extras || parsed.marker)
      advancedOpen.value = true
  }
}
function pastePackageInput(event: ClipboardEvent) {
  const value = event.clipboardData?.getData('text') ?? ''
  const parsed = parsePythonPackageInput(value)
  if (!parsed || parsed.name === value.trim()) return
  event.preventDefault()
  packageName.value = value
  normalizeNameInput()
}
function changeDeclarationMode(value: boolean | string | number) {
  if (value) {
    rawDeclaration.value = simpleDeclaration.value
    return
  }
  if (!rawDeclaration.value.trim()) {
    packageName.value = ''
    packageVersion.value = ''
    packageExtras.value = ''
    packageMarker.value = ''
    versionPolicy.value = 'auto'
    return
  }
  const parsed = parsePythonPackageInput(rawDeclaration.value)
  if (!parsed) {
    fullDeclaration.value = true
    return
  }
  packageName.value = parsed.name
  packageExtras.value = parsed.extras
  packageVersion.value = parsed.specifier
  packageMarker.value = parsed.marker
  versionPolicy.value = pythonVersionPolicy(packageVersion.value)
}
function submit(install: boolean) {
  if (props.busy || (install && !props.canInstall)) return
  editorError.value = ''
  if (!fullDeclaration.value) {
    normalizeNameInput()
    if (!/^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$/.test(packageName.value)) {
      editorError.value = 'invalidName'
      return
    }
    if (versionPolicy.value === 'exact' && !/^[vV]?\d[\w.!+-]*$/.test(exactVersion.value)) {
      editorError.value = 'invalidVersion'
      return
    }
  }
  const value = editorValue.value.trim()
  if (!canSubmit.value) return
  emit('submit', value, install)
}
</script>

<style scoped>
.python-req-form {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
}

.python-req-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.python-req-field__label {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-2);
}

.python-req-field :deep(.el-select) {
  width: 100%;
}

.python-req-mono :deep(.el-input__inner) {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

.python-req-advanced-disclosure {
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.python-req-advanced-disclosure > summary {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  list-style: none;
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-2);
  user-select: none;
}

.python-req-advanced-disclosure > summary::-webkit-details-marker {
  display: none;
}

/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.python-req-advanced-disclosure > summary > .fold-chev {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  transform: rotate(-90deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.python-req-advanced-disclosure[open] > summary > .fold-chev {
  transform: none;
}

.python-req-advanced-disclosure > summary:hover {
  color: var(--nk-ink);
}

.python-req-advanced-disclosure > summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
  border-radius: var(--nk-r-mark);
}

.python-package-advanced {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  padding-top: var(--nk-s-3);
}

.python-package-advanced :deep(.el-checkbox) {
  height: auto;
  white-space: normal;
}

.python-package-advanced :deep(.el-checkbox__label) {
  white-space: normal;
}

.python-req-hint {
  margin: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.python-packages-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.python-packages-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.python-packages-actions__cancel {
  margin-inline-end: auto;
}

@media (prefers-reduced-motion: reduce) {
  .python-req-advanced-disclosure > summary > .fold-chev {
    transition: none;
  }
}
</style>
