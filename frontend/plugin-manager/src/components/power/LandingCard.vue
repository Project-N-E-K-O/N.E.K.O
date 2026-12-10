<template>
  <SettingCard :id="cardElementId('projects')" :title="w('cards.projects')" :hint="w('projects.hint')" data-testid="landing-settings">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="landing-error" />
    <template v-if="view">
      <SettingRow
        :name="w('projects.mode')"
        :hint="w('projects.modeHint')"
        :more="view.mode === 'ask' ? t('power.landing.askHint') : t('power.landing.autoHint')"
        :more-label="w('more')"
      >
        <el-radio-group :model-value="view.mode" class="wb-segmented" :disabled="saving" :aria-label="w('projects.mode')" data-testid="landing-mode" @change="setMode">
          <el-radio-button value="auto" data-testid="landing-auto">{{ t('power.landing.auto') }}</el-radio-button>
          <el-radio-button value="ask" data-testid="landing-ask">{{ t('power.landing.ask') }}</el-radio-button>
        </el-radio-group>
      </SettingRow>
      <SettingRow :name="w('projects.inspect')" :hint="w('projects.inspectHint')" :more="t('power.landing.inspectHint')" :more-label="w('more')">
        <el-switch :model-value="view.inspect" :disabled="saving" :aria-label="w('projects.inspect')" data-testid="landing-inspect" @change="setInspect" />
      </SettingRow>
      <!-- Missing where the service has no such setting. -->
      <SettingRow
        v-if="view.beside"
        :name="w('projects.beside')"
        :hint="w('projects.besideHint')"
        :more="`${t('power.landing.beside.hint')} ${t('power.landing.beside.permission')}`"
        :more-label="w('more')"
      >
        <template v-if="view.beside === 'open'" #below>
          <p class="say warn">{{ t('power.landing.beside.openHint') }}</p>
        </template>
        <el-select
          :model-value="view.beside"
          class="pick"
          popper-class="landing-beside-popper"
          placement="bottom-end"
          :disabled="saving"
          :aria-label="w('projects.beside')"
          data-testid="landing-beside"
          @change="setBeside"
        >
          <!-- What each comes to is said with it, before it is chosen; the one that may go wrong says so in the color of a warning. -->
          <el-option v-for="choice in BESIDE" :key="choice" :value="choice" :label="t(`power.landing.beside.${choice}`)" :data-testid="`landing-beside-${choice}`">
            <span class="choice-name">{{ t(`power.landing.beside.${choice}`) }}</span>
            <span class="choice-hint" :class="{ warn: choice === 'open' }" :data-testid="`landing-beside-${choice}-hint`">{{ t(`power.landing.beside.${choice}Hint`) }}</span>
          </el-option>
        </el-select>
      </SettingRow>
      <p v-if="note" class="say" role="status" data-testid="landing-note">{{ note }}</p>
    </template>
    <template #foot>{{ t('power.landing.notes') }}</template>
  </SettingCard>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getLanding, setLanding } from '@/api/console'
import type { BesideChoice, LandingSettings } from '@/api/console'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import { describeConsoleError } from './powerFormat'

/**
 * How what a familiar changed in a git worktree of its own comes back into the project's directory:
 * at once, or once the user says so; and whether an inspector looks at it first every time. And
 * what becomes of work that waits for a familiar busy with something else, in a project without a
 * leader: the user is asked whether another is to do it in a worktree of its own, another is, or
 * it waits.
 */
const BESIDE: readonly BesideChoice[] = ['ask', 'open', 'queue']
const { t, te } = useI18n()
const { w } = useSettingsWords()
const view = ref<LandingSettings | null>(null)
const saving = ref(false)
const error = ref('')
const note = ref('')

async function save(changes: Partial<LandingSettings>) {
  if (saving.value) return
  saving.value = true
  note.value = ''
  try {
    view.value = await setLanding(changes)
    error.value = ''
    note.value = t('power.landing.saved')
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    saving.value = false
  }
}

const setMode = (mode: string | number | boolean | undefined) => {
  if (mode === 'auto' || mode === 'ask') void save({ mode })
}
const setInspect = (inspect: string | number | boolean) => void save({ inspect: inspect === true })
const setBeside = (beside: string | number | boolean | undefined) => {
  const choice = BESIDE.find(item => item === beside)
  if (choice) void save({ beside: choice })
}

onMounted(async () => {
  try {
    view.value = await getLanding()
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  }
})
</script>

<style scoped>
.block { margin: 8px 0; }
.say { margin: 4px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.warn { color: var(--nk-warn); }
.pick { width: 148px; }
.pick:not(:lang(zh)):not(:lang(ja)):not(:lang(ko)) { width: 216px; }
</style>

<style>
/* The list lives in a layer outside the component: a name and what it comes to, on as many lines as it takes. */
.landing-beside-popper { width: min(420px, calc(100vw - 32px)); }
.landing-beside-popper .el-select-dropdown__item { height: auto; padding: 8px 14px; line-height: 1.5; white-space: normal; }
.landing-beside-popper .choice-name, .landing-beside-popper .choice-hint { display: block; }
.landing-beside-popper .choice-hint { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.landing-beside-popper .choice-hint.warn { color: var(--nk-warn); }
</style>
