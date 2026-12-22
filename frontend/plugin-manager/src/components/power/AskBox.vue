<template>
  <div class="ask" data-testid="familiar-ask" :data-shape="shape">
    <strong>{{ headingText }}</strong>
    <!-- Its questions, each with what it offers to pick from; anything else it asks, as lines. -->
    <template v-if="shape === 'questions'">
      <div v-for="(item, index) in questions" :key="item.id" class="question" :data-question="item.id">
        <p class="text" data-testid="familiar-asked">{{ questions.length > 1 ? `${index + 1}. ${questionText(item)}` : questionText(item) }}</p>
        <div v-if="item.options.length" class="options" role="group" :aria-label="questionText(item)">
          <button
            v-for="(option, optionIndex) in item.options" :key="option.value || option.label" type="button" class="option"
            :class="{ on: isPicked(item, option.value || option.label) }" :aria-pressed="quick ? undefined : isPicked(item, option.value || option.label)"
            :disabled="held || isPlanOptionBlocked(option, optionIndex, item.options.length)" :data-option="option.value || option.label"
            @click="pick(item, option.value || option.label, isPlanReviseOption(option, optionIndex, item.options.length))"
          >
            <span class="label">{{ option.label }}</span>
            <span v-if="option.description" class="about">{{ option.description }}</span>
          </button>
        </div>
      </div>
    </template>
    <p v-for="(line, index) in (shape === 'questions' || hasStructuredSettingCard) ? [] : lines" :key="index" class="text" data-testid="familiar-asked">{{ line }}</p>
    <el-alert v-if="warning" :title="warning" type="warning" :closable="false" show-icon class="warning" data-testid="ask-warning" />

    <!-- Self-settings confirmation payload: warnings on top, default-expanded diffs below. -->
    <template v-if="settingChange || isSelfPersona">
      <el-alert
        v-for="(warn, index) in settingChange?.conflict_warnings ?? []"
        :key="`${warn.code}:${index}`"
        :title="settingConflictText(warn, t, te)"
        type="warning"
        :closable="false"
        show-icon
        class="warning"
        data-testid="ask-setting-conflict"
        :data-conflict-code="warn.code"
      />
      <el-alert
        v-if="settingChange?.restarts_session"
        :title="t('power.settings.warnings.restartsSession')"
        type="warning"
        :closable="false"
        show-icon
        class="warning"
        data-testid="ask-setting-restarts-session"
      />
      <el-alert
        v-if="settingChange?.clears_recent_history"
        :title="t('power.settings.warnings.clearsRecentHistory')"
        type="warning"
        :closable="false"
        show-icon
        class="warning"
        data-testid="ask-setting-clears-history"
      />
      <el-alert
        v-if="personaDiffMissing"
        :title="t('power.settings.warnings.missingDiff')"
        type="warning"
        :closable="false"
        show-icon
        class="warning"
        data-testid="ask-setting-missing-diff"
      />
      <div v-if="settingChange" class="setting-change" data-testid="ask-setting-change">
        <div class="setting-meta">
          <span v-if="settingChange.setting_key" class="setting-key" data-testid="ask-setting-key">
            {{ settingKeyLabel(settingChange.setting_key, t, te) }}
          </span>
          <span v-if="settingChange.target_name" class="muted" data-testid="ask-setting-target">
            {{ settingChange.target_name }}
          </span>
          <el-tag v-if="settingChange.risk" size="small" effect="plain" :type="settingRiskType(settingChange.risk)" data-testid="ask-setting-risk">
            {{ settingRiskText(settingChange.risk) }}
          </el-tag>
          <el-tag v-if="settingChange.via" size="small" effect="plain" type="info" data-testid="ask-setting-via">
            {{ settingViaText(settingChange.via) }}
          </el-tag>
        </div>
        <details v-if="settingChange.diffs.length" class="setting-diffs" data-testid="ask-setting-diffs" open>
          <summary class="setting-diffs-head">
            {{ t('power.settings.diffHeading', { count: settingChange.diffs.length }) }}
          </summary>
          <ul class="diff-list">
            <li v-for="(diff, index) in settingChange.diffs" :key="`${diff.field}:${index}`" class="diff-row" :data-diff-field="diff.field">
              <span class="diff-field">{{ settingFieldLabel(diff.field, t, te) }}</span>
              <span class="diff-values">
                <span class="diff-before" data-testid="ask-setting-diff-before">{{ formatSettingValue(diff.before, t, te, { inherited: diff.before_inherited, field: diff.field, gender: settingChange.target_gender }) }}</span>
                <NekoIcon :icon="iconArrowRight" class="diff-arrow" />
                <span class="diff-after" data-testid="ask-setting-diff-after">{{ formatSettingValue(diff.after, t, te, { field: diff.field, gender: settingChange.target_gender }) }}</span>
              </span>
            </li>
          </ul>
        </details>
      </div>
    </template>

    <!-- Full plan preview for plan-mode approvals: expanded by default so the full plan is visible before approval. -->
    <details v-if="planText" class="plan-preview" data-testid="ask-plan-preview" :open="planOpen" @toggle="onPlanToggle">
      <summary class="plan-head">
        <span>{{ t('power.ask.planPreview') }}</span>
        <span v-if="planPath" class="muted plan-path">{{ planPath }}</span>
        <button type="button" class="copy" data-testid="ask-copy-plan" @click.prevent="copyPlan">
          {{ copiedPlan ? t('power.ask.copied') : t('power.ask.copy') }}
        </button>
      </summary>
      <pre ref="planTextEl" class="whole plan-body" data-testid="ask-plan-text" tabindex="0">{{ planText }}</pre>
    </details>

    <!-- What it wants to be allowed to do, whole: a long command is never shown cut here. -->
    <template v-if="whole">
      <div class="whole-head">
        <span class="muted">{{ t(`power.ask.${whole.kind}`) }}</span>
        <button type="button" class="copy" data-testid="ask-copy" @click="copy">{{ copied ? t('power.ask.copied') : t('power.ask.copy') }}</button>
      </div>
      <pre ref="wholeText" class="whole" data-testid="ask-whole" tabindex="0">{{ whole.text }}</pre>
    </template>
    <dl v-if="facts.length" class="facts" data-testid="ask-facts">
      <div v-for="fact in facts" :key="fact.name" :data-fact="fact.name"><dt>{{ fact.label }}</dt><dd>{{ fact.value }}</dd></div>
    </dl>
    <p v-if="hint" class="muted hint" data-testid="ask-hint">{{ hint }}</p>

    <template v-if="shape === 'permission'">
      <div class="choices">
        <el-button
          v-for="option in permissionOptions"
          :key="option"
          :type="option !== 'deny' ? 'primary' : mild ? 'info' : 'danger'"
          plain
          :loading="busy === `choice:${option}`"
          :disabled="held || ((cronPayloadMissing || personaDiffMissing) && option !== 'deny')"
          :data-choice="option"
          @click="choose(option)"
        >{{ choiceLabel(ask, option, t, te) }}</el-button>
      </div>
      <!-- A sentence to go with the choice. Not an answer of its own: words alone would be read as a refusal. -->
      <el-input v-if="!noNote" v-model="reply" class="note" :placeholder="t('power.ask.notePlaceholder')" :aria-label="t('power.ask.noteLabel')" data-testid="familiar-note" />
    </template>
    <template v-else>
      <div v-if="shape === 'confirmation'" class="choices">
        <el-button type="primary" plain :disabled="held" data-confirm="yes" @click="confirm(true)">{{ t('power.ask.confirm.yes') }}</el-button>
        <el-button :disabled="held" data-confirm="no" @click="confirm(false)">{{ t('power.ask.confirm.no') }}</el-button>
      </div>
      <div class="say">
        <div class="typed" :data-fit="replyHint">
          <el-input
            v-model="reply" :disabled="planBlocked" :placeholder="replyHint"
            data-testid="familiar-reply" @keydown="enterKey.down" @keyup.enter="enterKey.up(send)"
          />
        </div>
        <el-button type="primary" :loading="busy === 'answer'" :disabled="!ready || held || planBlocked" data-testid="familiar-answer" @click="send">
          {{ t('power.space.familiars.answer') }}
        </el-button>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconArrowRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import type { BoardAsk } from '@/api/console'
import { useEnterKey } from '@/utils/enterKey'
import {
  askFacts, askLines, askOptions, askQuestions, askShape, askWarning, askWhole, besideHint, choiceLabel, confirmation,
  formatSettingValue, isBeside, isHostAsk, isPlanApprovalAsk, isSelfPersonaAsk, isSelfSettingAsk, isStaffing,
  planApprovalHeading, settingChangeOf, settingConflictText, settingFieldLabel, settingKeyLabel, useTookPlace,
} from './ask'
import type { AskQuestion, GivenAnswer } from './ask'

/**
 * What a familiar asks the user while it waits, with what it would do shown
 * whole, and the ways to answer: buttons for what can be picked, and a line
 * for words beside them. Whoever shows it sends the answer.
 */
/** `noNote`: nothing could take a sentence added to an approval (a plugin does the work, not a familiar): the line for one is left out. */
/** `place`: the commission that asks, where the page keeps which question each showed last (`rememberAsks`). */
const props = defineProps<{ ask: BoardAsk; busy: string; noNote?: boolean; place?: string | null }>()
const emit = defineEmits<{ answer: [given: GivenAnswer] }>()
const { t, te } = useI18n()
const reply = ref('')
// Which options of each question are picked, by the question's id.
const picked = ref<Record<string, string[]>>({})
// Another question took this one's place a moment ago: its buttons wait, so that a press on
// its way to the last one does not answer it.
const tookPlace = useTookPlace()
const settling = ref(false)
let settled: ReturnType<typeof setTimeout> | null = null
function holdBack(ms: number) {
  if (settled) clearTimeout(settled)
  settled = null
  settling.value = ms > 0
  if (ms > 0) settled = setTimeout(() => { settling.value = false }, ms)
}
// Drawn anew for a commission that showed another question a moment ago: held back as well, and
// for what is left of that moment where it is this one that was taken away and is drawn again.
holdBack(tookPlace(props.place, props.ask.id))
const planOpen = ref(true)
const planText = computed(() => (typeof props.ask.plan_text === 'string' && props.ask.plan_text.trim() ? props.ask.plan_text : ''))
const planPath = computed(() => (typeof props.ask.plan_path === 'string' ? props.ask.plan_path.trim() : ''))
const planSummary = computed(() => (typeof props.ask.plan_summary === 'string' ? props.ask.plan_summary.trim() : ''))
const isPlanApproval = computed(() => isPlanApprovalAsk(props.ask) || Boolean(planText.value))
const planBlocked = computed(() => isPlanApproval.value && (!planText.value || !planOpen.value))
const held = computed(() => props.busy !== '' || settling.value)

function isPlanReviseOption(option: { role?: string; value?: string }, index: number, total: number): boolean {
  if (option.role === 'revise' || option.value === 'revise') return true
  if (option.role === 'approve' || option.value === 'approve_keep' || option.value === 'approve_clear') return false
  return total > 1 && index === total - 1
}
function isPlanOptionBlocked(option: { role?: string; value?: string }, index: number, total: number): boolean {
  return planBlocked.value && !isPlanReviseOption(option, index, total)
}
const copied = ref(false)
const copiedPlan = ref(false)
const wholeText = ref<HTMLElement | null>(null)
const planTextEl = ref<HTMLElement | null>(null)

function onPlanToggle(event: Event) {
  planOpen.value = Boolean((event.target as HTMLDetailsElement | null)?.open)
}
function questionText(item: AskQuestion): string {
  const trimmedPlan = planText.value.trim()
  if (trimmedPlan) {
    if (planSummary.value && item.text === `${planSummary.value}\n\n${trimmedPlan}`) {
      return planSummary.value
    }
    if (item.text.trim() === trimmedPlan) {
      return item.header || t('power.ask.planPreview')
    }
  }
  return item.text
}

const lines = computed(() => askLines(props.ask, t, te))
const whole = computed(() => askWhole(props.ask))
const settingChange = computed(() => settingChangeOf(props.ask.detail))
const isSelfSetting = computed(() => isSelfSettingAsk(props.ask))
const isSelfPersona = computed(() => isSelfPersonaAsk(props.ask))
const hasStructuredSettingCard = computed(() => Boolean(
  settingChange.value && (settingChange.value.setting_key || settingChange.value.diffs.length > 0),
))
const personaDiffMissing = computed(() => isSelfPersona.value && (!settingChange.value || settingChange.value.diffs.length === 0))
const SELF_SETTING_ALLOWED_CHOICES = new Set(['once', 'deny'])
const permissionOptions = computed(() => {
  const options = askOptions(props.ask)
  return isSelfSetting.value ? options.filter(option => SELF_SETTING_ALLOWED_CHOICES.has(option)) : options
})
const cronPayloadMissing = computed(() => {
  const command = props.ask.detail?.command
  return props.ask.category === 'cron_schedule' && (typeof command !== 'string' || !command.trim())
})
function settingRiskType(risk: string): 'danger' | 'warning' | 'info' {
  if (risk === 'persona') return 'danger'
  if (risk === 'medium') return 'warning'
  return 'info'
}
function settingRiskText(risk: string): string {
  const key = `power.settings.risk.${risk}`
  return te(key) ? t(key) : risk
}
function settingViaText(via: string): string {
  const key = `power.settings.via.${via}`
  return te(key) ? t(key) : via
}
const facts = computed(() => askFacts(props.ask, t, te))
const warning = computed(() => askWarning(props.ask, t))
// Whether another familiar is to do what waits for a busy one: refusing it is no danger, it only waits.
const beside = computed(() => isBeside(props.ask))
// NekoPower's own question, and no familiar's: of another beside a busy one, or of a leader for a project.
const fromHost = computed(() => isHostAsk(props.ask))
const headingText = computed(() => {
  if (isSelfPersona.value && te('power.ask.categories.self_persona')) {
    return t('power.ask.categories.self_persona')
  }
  if (isSelfSetting.value && te('power.ask.categories.self_setting')) {
    return t('power.ask.categories.self_setting')
  }
  if (isPlanApproval.value) {
    const planHeader = planApprovalHeading(props.ask, t, te)
    if (planHeader) return planHeader
  }
  return fromHost.value ? t('power.ask.beside.heading') : t('power.space.familiars.asks')
})
// Refusing it stops nothing: the work waits, or goes on as it would have.
const mild = computed(() => beside.value || isStaffing(props.ask))
const hint = computed(() => besideHint(props.ask, t, te))
const shape = computed(() => askShape(props.ask))
const replyHint = computed(() => t(shape.value === 'words' ? 'power.space.familiars.answerPlaceholder' : 'power.ask.addPlaceholder'))
const questions = computed(() => askQuestions(props.ask, t, te))
// One question with one option to pick: pressing the option is the answer, with what was typed.
const quick = computed(() => questions.value.length === 1 && !questions.value[0].multi)
const somePicked = computed(() => Object.values(picked.value).some(labels => labels.length))
const ready = computed(() => Boolean(reply.value.trim()) || (shape.value === 'questions' && somePicked.value))

const isPicked = (item: AskQuestion, label: string) => (picked.value[item.id] ?? []).includes(label)
function pick(item: AskQuestion, label: string, allowWhenPlanBlocked = false) {
  if (held.value || (planBlocked.value && !allowWhenPlanBlocked)) return
  if (quick.value) {
    emit('answer', { selected: { [item.id]: [label] }, text: planBlocked.value ? '' : reply.value })
    return
  }
  const had = picked.value[item.id] ?? []
  const now = had.includes(label) ? had.filter(each => each !== label) : item.multi ? [...had, label] : [label]
  picked.value = { ...picked.value, [item.id]: now }
}
function choose(option: string) {
  if (held.value) return
  if (isSelfSetting.value && !SELF_SETTING_ALLOWED_CHOICES.has(option)) return
  if ((cronPayloadMissing.value || personaDiffMissing.value) && option !== 'deny') return
  emit('answer', { choice: option, note: reply.value.trim() || undefined })
}
function confirm(yes: boolean) {
  if (held.value) return
  emit('answer', confirmation(yes, reply.value))
}
// The Enter that picks a word being composed (Chinese, Japanese) is let go of like any other, and is no
// Enter to send by: whether it was that one is known as it is pressed, not as it is let go of.
const enterKey = useEnterKey()
function send() {
  // Enter sends no more than the button would: nothing while an answer is on its way.
  if (held.value || planBlocked.value || !ready.value) return
  if (shape.value === 'questions' && somePicked.value) emit('answer', { selected: picked.value, text: reply.value })
  else emit('answer', { text: reply.value })
}
function selectAllText(box: HTMLElement | null) {
  const marked = window.getSelection()
  if (!box || !marked) return
  const all = document.createRange()
  all.selectNodeContents(box)
  marked.removeAllRanges()
  marked.addRange(all)
  box.focus()
}
async function copy() {
  if (!whole.value) return
  const askId = props.ask.id
  try {
    await navigator.clipboard.writeText(whole.value.text)
    if (props.ask.id !== askId) return
    copied.value = true
  } catch {
    if (props.ask.id !== askId) return
    // No clipboard here (a page that is not served safely has none): all of the text is marked
    // instead, so that the keys copy it and it shows that nothing was copied yet.
    copied.value = false
    selectAllText(wholeText.value)
  }
}
async function copyPlan() {
  if (!planText.value) return
  const askId = props.ask.id
  try {
    await navigator.clipboard.writeText(planText.value)
    if (props.ask.id !== askId) return
    copiedPlan.value = true
  } catch {
    if (props.ask.id !== askId) return
    copiedPlan.value = false
    selectAllText(planTextEl.value)
  }
}
// Another question: what was typed for the last one is not its answer.
watch(() => props.ask.id, () => {
  reply.value = ''
  picked.value = {}
  copied.value = false
  copiedPlan.value = false
  planOpen.value = true
  holdBack(tookPlace(props.place, props.ask.id, true))
})
onBeforeUnmount(() => { if (settled) clearTimeout(settled) })
defineExpose({ clear: () => { reply.value = ''; picked.value = {} } })
</script>

<style scoped>
.ask { margin-top: 10px; padding: 12px; border: 1px solid var(--nk-card-edge); border-left: 3px solid var(--nk-warn); border-radius: var(--nk-r-ctl); background: var(--nk-card); }
.text { margin: 6px 0; line-height: 1.6; white-space: pre-wrap; overflow-wrap: anywhere; }
.muted { color: var(--nk-ink-2); font-size: var(--nk-fs-xs); }
.warning { margin: 6px 0; }
.whole-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 6px; }
.copy { font: inherit; font-size: var(--nk-fs-xs); color: var(--nk-primary-ink); background: none; border: 0; padding: 0; cursor: pointer; }
.whole { margin: 4px 0 8px; padding: 10px 12px; max-height: 220px; overflow: auto; white-space: pre-wrap; word-break: break-all; font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); line-height: 1.6; letter-spacing: 0; border-radius: var(--nk-r-row); background: var(--nk-surface-sunken); }
.plan-preview { margin: 8px 0; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-row); background: var(--nk-surface-2); padding: 6px 10px; }
.plan-head { display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: var(--nk-fs-xs); font-weight: 500; }
.plan-path { font-weight: 400; font-family: var(--nk-font-mono); letter-spacing: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }
.plan-body { max-height: 280px; margin-bottom: 2px; word-break: break-word; }
.facts { margin: 0 0 8px; font-size: var(--nk-fs-xs); }
.facts div { display: flex; gap: 8px; }
.facts dt { flex: none; color: var(--nk-ink-2); }
.facts dd { margin: 0; overflow-wrap: anywhere; white-space: pre-line; }
.hint { margin: 0 0 8px; line-height: 1.6; }
.choices { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.choices .el-button { margin-left: 0; }
.note { margin-top: 8px; }
.question + .question { margin-top: 8px; }
.options { display: flex; flex-wrap: wrap; gap: 8px; }
.option { display: flex; flex-direction: column; gap: 2px; max-width: 100%; padding: 6px 12px; font: inherit; text-align: left; cursor: pointer; color: inherit; border: 1px solid var(--nk-edge); border-radius: var(--nk-r-row); background: var(--nk-surface-2); }
.option:hover:not(:disabled), .option:focus-visible { border-color: var(--nk-primary); outline: none; }
.option:disabled { cursor: default; opacity: 0.6; }
.option.on { border-color: var(--nk-primary); background: var(--nk-primary-soft); }
.option .label { font-weight: 500; color: var(--nk-primary-ink); overflow-wrap: anywhere; }
.option .about { font-size: var(--nk-fs-xs); color: var(--nk-ink-2); overflow-wrap: anywhere; }
/* What is typed keeps room for the whole hint (`data-fit`, unseen): in a card too narrow for it and the button
   beside each other, the button goes under it. */
.say { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; margin-top: 8px; }
.typed { flex: 1 1 auto; min-width: 0; max-width: 100%; }
.typed::after { content: attr(data-fit); display: block; height: 0; padding-inline: 14px; overflow: hidden; visibility: hidden; white-space: nowrap; font-size: var(--el-font-size-base); letter-spacing: var(--nk-type-hint-track); }
.setting-change { margin: 8px 0; padding: 8px 10px; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-row); background: var(--nk-surface-2); }
.setting-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 6px; }
.setting-key { font-weight: 500; font-size: var(--nk-fs-sm); }
.setting-diffs { margin-top: 4px; }
.setting-diffs-head { cursor: pointer; font-size: var(--nk-fs-xs); font-weight: 500; color: var(--nk-ink-2); }
.diff-list { list-style: none; margin: 6px 0 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.diff-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px; font-size: var(--nk-fs-xs); line-height: 1.5; }
.diff-field { font-weight: 500; color: var(--nk-ink); }
.diff-values { display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: 6px; overflow-wrap: anywhere; }
.diff-before { color: var(--nk-ink-2); text-decoration: line-through; background: var(--nk-surface-sunken); padding: 1px 6px; border-radius: var(--nk-r-mark); white-space: pre-wrap; }
.diff-arrow { align-self: center; width: 14px; height: 14px; color: var(--nk-ink-2); }
.diff-after { color: var(--nk-primary-ink); font-weight: 500; background: var(--nk-primary-soft); padding: 1px 6px; border-radius: var(--nk-r-mark); white-space: pre-wrap; }
</style>
