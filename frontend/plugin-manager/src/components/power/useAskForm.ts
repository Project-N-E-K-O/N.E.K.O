/**
 * The answer to what a familiar asks, while it is being made: what kind of question it is, which
 * answers there are and which of them may be given now, what was picked and typed so far. How it
 * looks is whoever shows it: the box on the console's pages (`AskBox.vue`), the card that takes the
 * place of the input in the agency (`src/agency/components/AskCard.vue`).
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { BoardAsk } from '@/api/console'
import {
  askFacts, askLines, askOptions, askQuestions, askShape, askWarning, askWhole, besideHint, confirmation, isBeside, isHostAsk, isPlanApprovalAsk,
  isSelfPersonaAsk, isSelfSettingAsk, isStaffing, planApprovalHeading, settingChangeOf, useTookPlace,
} from './ask'
import type { AskQuestion, GivenAnswer } from './ask'

/** Of a change to her own settings: allowed once or refused, never for good. */
const SELF_SETTING_ALLOWED_CHOICES = new Set(['once', 'deny'])

export function useAskForm(source: {
  ask: () => BoardAsk
  /** With which button an answer is on its way; empty when none is. */
  busy: () => string
  /** The commission that asks, where the page keeps which question each showed last (`rememberAsks`). */
  place?: () => string | null | undefined
  answer: (given: GivenAnswer) => void
  /** False: an option that is pressed is only picked, also where there is but one question; what was picked is sent apart. */
  atOnce?: boolean
}) {
  const { t, te } = useI18n()
  const ask = computed(source.ask)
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
  holdBack(tookPlace(source.place?.(), ask.value.id))
  const planOpen = ref(true)
  const planText = computed(() => (typeof ask.value.plan_text === 'string' && ask.value.plan_text.trim() ? ask.value.plan_text : ''))
  const planPath = computed(() => (typeof ask.value.plan_path === 'string' ? ask.value.plan_path.trim() : ''))
  const planSummary = computed(() => (typeof ask.value.plan_summary === 'string' ? ask.value.plan_summary.trim() : ''))
  const isPlanApproval = computed(() => isPlanApprovalAsk(ask.value) || Boolean(planText.value))
  const planBlocked = computed(() => isPlanApproval.value && (!planText.value || !planOpen.value))
  const held = computed(() => source.busy() !== '' || settling.value)

  function isPlanReviseOption(option: { role?: string; value?: string }, index: number, total: number): boolean {
    if (option.role === 'revise' || option.value === 'revise') return true
    if (option.role === 'approve' || option.value === 'approve_keep' || option.value === 'approve_clear') return false
    return total > 1 && index === total - 1
  }
  function isPlanOptionBlocked(option: { role?: string; value?: string }, index: number, total: number): boolean {
    return planBlocked.value && !isPlanReviseOption(option, index, total)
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

  const lines = computed(() => askLines(ask.value, t, te))
  const whole = computed(() => askWhole(ask.value))
  const settingChange = computed(() => settingChangeOf(ask.value.detail))
  const isSelfSetting = computed(() => isSelfSettingAsk(ask.value))
  const isSelfPersona = computed(() => isSelfPersonaAsk(ask.value))
  const hasStructuredSettingCard = computed(() => Boolean(
    settingChange.value && (settingChange.value.setting_key || settingChange.value.diffs.length > 0),
  ))
  const personaDiffMissing = computed(() => isSelfPersona.value && (!settingChange.value || settingChange.value.diffs.length === 0))
  const permissionOptions = computed(() => {
    const options = askOptions(ask.value)
    return isSelfSetting.value ? options.filter(option => SELF_SETTING_ALLOWED_CHOICES.has(option)) : options
  })
  const cronPayloadMissing = computed(() => {
    const command = ask.value.detail?.command
    return ask.value.category === 'cron_schedule' && (typeof command !== 'string' || !command.trim())
  })
  const facts = computed(() => askFacts(ask.value, t, te))
  const warning = computed(() => askWarning(ask.value, t))
  // Whether another familiar is to do what waits for a busy one: refusing it is no danger, it only waits.
  const beside = computed(() => isBeside(ask.value))
  // NekoPower's own question, and no familiar's: of another beside a busy one, or of a leader for a project.
  const fromHost = computed(() => isHostAsk(ask.value))
  /** What the question is about where it is of a kind of its own; empty for any other. */
  const topic = computed(() => {
    if (isSelfPersona.value && te('power.ask.categories.self_persona')) return t('power.ask.categories.self_persona')
    if (isSelfSetting.value && te('power.ask.categories.self_setting')) return t('power.ask.categories.self_setting')
    return isPlanApproval.value ? planApprovalHeading(ask.value, t, te) : ''
  })
  const headingText = computed(() => topic.value || (fromHost.value ? t('power.ask.beside.heading') : t('power.space.familiars.asks')))
  // Refusing it stops nothing: the work waits, or goes on as it would have.
  const mild = computed(() => beside.value || isStaffing(ask.value))
  const hint = computed(() => besideHint(ask.value, t, te))
  const shape = computed(() => askShape(ask.value))
  const questions = computed(() => askQuestions(ask.value, t, te))
  // One question with one option to pick: pressing the option is the answer, with what was typed.
  const quick = computed(() => source.atOnce !== false && questions.value.length === 1 && !questions.value[0].multi)
  const somePicked = computed(() => Object.values(picked.value).some(labels => labels.length))
  const ready = computed(() => Boolean(reply.value.trim()) || (shape.value === 'questions' && somePicked.value))

  const isPicked = (item: AskQuestion, label: string) => (picked.value[item.id] ?? []).includes(label)
  function pick(item: AskQuestion, label: string, allowWhenPlanBlocked = false) {
    if (held.value || (planBlocked.value && !allowWhenPlanBlocked)) return
    if (quick.value) {
      source.answer({ selected: { [item.id]: [label] }, text: planBlocked.value ? '' : reply.value })
      return
    }
    const had = picked.value[item.id] ?? []
    const now = had.includes(label) ? had.filter(each => each !== label) : item.multi ? [...had, label] : [label]
    picked.value = { ...picked.value, [item.id]: now }
  }
  /** Whether a request for approval may be answered with this now: what is asked has to be known to be allowed. */
  const mayChoose = (option: string) =>
    !(isSelfSetting.value && !SELF_SETTING_ALLOWED_CHOICES.has(option))
    && !((cronPayloadMissing.value || personaDiffMissing.value) && option !== 'deny')
  function choose(option: string) {
    if (held.value || !mayChoose(option)) return
    source.answer({ choice: option, note: reply.value.trim() || undefined })
  }
  function confirm(yes: boolean) {
    if (held.value) return
    source.answer(confirmation(yes, reply.value))
  }
  function send() {
    // Enter sends no more than the button would: nothing while an answer is on its way.
    if (held.value || planBlocked.value || !ready.value) return
    if (shape.value === 'questions' && somePicked.value) source.answer({ selected: picked.value, text: reply.value })
    else source.answer({ text: reply.value })
  }
  function clear() {
    reply.value = ''
    picked.value = {}
  }
  // Another question: what was typed for the last one is not its answer.
  watch(() => ask.value.id, () => {
    clear()
    planOpen.value = true
    holdBack(tookPlace(source.place?.(), ask.value.id, true))
  })
  onBeforeUnmount(() => { if (settled) clearTimeout(settled) })

  return {
    reply, picked, held, planOpen, planText, planPath, isPlanApproval, planBlocked, isPlanReviseOption, isPlanOptionBlocked, questionText,
    lines, whole, settingChange, isSelfSetting, isSelfPersona, hasStructuredSettingCard, personaDiffMissing, permissionOptions, cronPayloadMissing,
    facts, warning, beside, fromHost, topic, headingText, mild, hint, shape, questions, quick, somePicked, ready,
    isPicked, pick, mayChoose, choose, confirm, send, clear,
  }
}
