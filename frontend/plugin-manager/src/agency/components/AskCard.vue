<template>
  <!-- In the place of the input: what it asks, whole, and the ways to answer. It cannot be put away, only answered, left, or stopped with the work. -->
  <section
    ref="card" class="ask nk-shell-enter" tabindex="-1" :aria-label="title" :data-shape="look" data-testid="ask-card"
    @keydown="onKey"
  >
    <header class="ask__head">
      <FamiliarBadge size="sm" :avatar="row.avatar" :preset="row.preset" :runtime="row.runtime" pose="waiting" />
      <h2 class="ask__title">{{ title }}</h2>
      <span v-if="pages > 1" class="ask__aside nk-num" data-testid="ask-page">{{ page + 1 }} / {{ pages }}</span>
      <span v-else-if="row.asks_behind > 0" class="ask__aside" data-testid="ask-behind">{{ n('ask.behind', row.asks_behind) }}</span>
      <button v-if="look !== 'permit' || fromHost" type="button" class="nk-winbtn ask__x" :disabled="held" :aria-label="t('composer.stop')" :title="t('composer.stop')" data-testid="ask-stop" @click="emit('stop')"><NekoIcon :icon="iconX" :size="14" /></button>
    </header>

    <div v-if="hasBody" class="ask__body">
      <p v-if="why" class="ask__why nk-selectable">{{ why }}</p>
      <p v-for="line in cautions" :key="line" class="ask__caution"><NekoIcon :icon="iconWarning" class="ask__sign" /><span>{{ line }}</span></p>

      <!-- What it would do, whole: a long command is never cut here, it scrolls. -->
      <div v-if="whole" class="nk-code nk-code--wrap ask__whole" data-testid="ask-whole">
        <pre class="nk-code__body" tabindex="0">{{ whole.text }}</pre>
        <p v-if="where" class="nk-code__foot">{{ where }}</p>
      </div>
      <!-- A change to a setting: what it is, and what it would be. -->
      <dl v-if="settingChange?.diffs.length" class="ask__changes" data-testid="ask-changes">
        <div v-for="(diff, index) in settingChange.diffs" :key="`${diff.field}:${index}`">
          <dt>{{ settingFieldLabel(diff.field, tt, te) }}</dt>
          <dd><del>{{ formatSettingValue(diff.before, tt, te, { inherited: diff.before_inherited, field: diff.field, gender: settingChange.target_gender }) }}</del><NekoIcon :icon="iconArrowRight" class="ask__to" /><ins>{{ formatSettingValue(diff.after, tt, te, { field: diff.field, gender: settingChange.target_gender }) }}</ins></dd>
        </div>
      </dl>
      <dl v-if="factsLeft.length" class="ask__facts">
        <div v-for="fact in factsLeft" :key="fact.name"><dt>{{ fact.label }}</dt><dd>{{ fact.value }}</dd></div>
      </dl>
      <!-- A plan to look over. -->
      <template v-if="planText">
        <button type="button" class="ask__fold" :aria-expanded="planOpen" @click="planOpen = !planOpen"><NekoIcon :icon="iconChevRight" class="ask__chev" :class="{ 'is-open': planOpen }" /><span>{{ tt('power.ask.planPreview') }}</span></button>
        <FoldBox :open="planOpen"><div class="ask__plan"><ProseText :text="planText" /></div></FoldBox>
      </template>

      <!-- One question a screen; each answer a line that can be pressed anywhere. -->
      <div v-if="question" class="ask__options" :role="question.multi ? 'group' : 'radiogroup'" :aria-label="questionText(question)">
        <button
          v-for="(option, index) in question.options" :key="option.value || option.label" type="button" class="opt" :role="question.multi ? 'checkbox' : 'radio'"
          :aria-checked="isOn(option.value || option.label)" :disabled="held || isPlanOptionBlocked(option, index, question.options.length)"
          :data-option="option.value || option.label" @click="choose(option.value || option.label)"
        >
          <i v-if="question.multi" class="nk-pawmark" :class="{ 'is-on': isOn(option.value || option.label) }" />
          <span v-else class="opt__star"><i class="nk-star" /></span>
          <span class="opt__text"><span class="opt__name">{{ option.label }}</span><span v-if="option.description" class="opt__about">{{ option.description }}</span></span>
          <kbd v-if="index < 9" aria-hidden="true">{{ index + 1 }}</kbd>
        </button>
        <button v-if="!own[question.id]" type="button" class="opt opt--own" :disabled="held" data-option="own" @click="openOwn"><NekoIcon :icon="iconEdit" class="opt__pen" /><span class="opt__name">{{ t('ask.own') }}</span></button>
      </div>
      <!-- The answer itself, where it is given in words. -->
      <textarea
        v-if="writes" ref="field" v-model="typed" class="ask__field" rows="2" :placeholder="t('ask.wordsPlaceholder')" :aria-label="t('ask.words')" data-testid="ask-words"
        @keydown="enterKey.down" @keyup.enter.exact="fieldUp"
      />
    </div>

    <!-- The other answers, each a line; and a word to go with whichever is given. -->
    <FoldBox v-if="others.length" :open="more">
      <div class="ask__others">
        <button v-for="item in others" :key="item.id" type="button" class="opt" :disabled="held" :data-answer="item.id" @click="item.run()">
          <span class="opt__text"><span class="opt__name">{{ item.name }}</span><span v-if="item.about" class="opt__about">{{ item.about }}</span></span>
        </button>
        <textarea v-model="reply" class="ask__field" rows="1" :placeholder="t('ask.notePlaceholder')" :aria-label="t('ask.note')" data-testid="ask-note" @keydown="enterKey.down" @keyup.enter.exact="fieldUp" />
      </div>
    </FoldBox>

    <footer class="ask__acts">
      <button v-if="page > 0" type="button" class="textlink" :disabled="held" @click="page -= 1">{{ t('ask.back') }}</button>
      <button type="button" class="nk-btn nk-btn--sm" :class="final ? 'nk-btn--danger' : grave ? 'nk-btn--secondary' : 'nk-btn--primary'" :disabled="!mainReady || held" data-testid="ask-main" @click="main"><span>{{ mainWord }}</span></button>
      <button v-if="refuseWord" ref="refusal" type="button" class="nk-btn nk-btn--secondary nk-btn--sm" :disabled="held" data-testid="ask-refuse" @click="refuse"><span>{{ refuseWord }}</span></button>
      <button v-if="others.length" type="button" class="textlink" :aria-expanded="more" data-testid="ask-more" @click="more = !more"><span>{{ t('ask.others') }}</span><NekoIcon :icon="iconChevDown" class="ask__caret" :class="{ 'is-open': more }" /></button>
      <span v-if="error" class="ask__error" role="alert">{{ error }}</span>
      <span v-else class="ask__keys" aria-hidden="true"><span v-if="mainReady && !grave"><kbd>Enter</kbd> {{ mainWord }}</span><span v-if="refuseWord"><kbd>Esc</kbd> {{ refuseWord }}</span></span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, shallowReactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconArrowRight, iconChevDown, iconChevRight, iconEdit, iconWarning, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import type { BoardAsk } from '@/api/console'
import { partnerOf, choiceLabel, describeAnswerError, formatSettingValue, settingConflictText, settingFieldLabel, settingKeyLabel } from '@/components/power/ask'
import type { GivenAnswer } from '@/components/power/ask'
import { useAskForm } from '@/components/power/useAskForm'
import { useEnterKey } from '@/utils/enterKey'
import FamiliarBadge from './FamiliarBadge.vue'
import FoldBox from './FoldBox.vue'
import ProseText from './ProseText'
import { askTitle } from '../asks'
import type { SessionRow } from '../journal/types'
import { isOurs } from '../summon/kindRow'
import { useWords } from '../words'

/**
 * `quiet`: how long the keys are let go by at first, in milliseconds: the user was typing when it came.
 * `answer`: gives the answer, and has the work stopped with it where that was asked for as well; fails when the
 * answer was not taken. It is the page's to do: that it is answered may be pushed before the host's own reply
 * is here, and then this card is gone already. `stop`: no answer, the work is to stop. Where a familiar asks for leave,
 * refusing can stop it as well, and there is no cross.
 */
const props = defineProps<{ row: SessionRow; ask: BoardAsk; commission: string; quiet: number; stopping: boolean; answer: (given: GivenAnswer, andStop: boolean) => Promise<void> }>()
const emit = defineEmits<{ stop: [] }>()
const { t, n, has } = useWords()
const { t: tt, te } = useI18n()

/** The questions an answer to which is on its way: none waits for another. */
const going = shallowReactive(new Set<string>())
const mine = () => props.ask.id ?? ''
const busy = computed(() => (props.stopping || going.has(mine()) ? 'answer' : ''))
const error = ref('')
// The place is the conversation's, whatever asks there: a second press on the cross is not to stop the next thing in hand, unseen.
const form = useAskForm({ ask: () => props.ask, busy: () => busy.value, place: () => props.row.id, answer: (given) => void give(given), atOnce: false })
const {
  reply, held, planOpen, planText, planBlocked, isPlanOptionBlocked, questionText, lines, whole, settingChange, isSelfSetting, permissionOptions,
  facts, warning, fromHost, topic, hint, shape, questions, isPicked, pick, mayChoose, confirm,
} = form

/** The four looks: allow or not, yes or no, pick from what is offered, or answer in words. */
const look = computed(() => (shape.value === 'permission' ? 'permit' : shape.value === 'confirmation' ? 'yesno' : shape.value === 'questions' ? 'pick' : 'words'))
const page = ref(0)
const pages = computed(() => (look.value === 'pick' ? questions.value.length : 1))
const question = computed(() => (look.value === 'pick' ? questions.value[page.value] ?? null : null))
const title = computed(() => {
  if (topic.value) return topic.value
  if (question.value) return questionText(question.value)
  if (look.value === 'permit' && !fromHost.value) return askTitle(props.ask, props.row.name, { t, has }, tt, te)
  return lines.value[0] || t('ask.title.other', { name: props.row.name })
})
const why = computed(() => {
  // Of a change to a setting: which, and whose.
  const change = settingChange.value
  const whose = change ? [change.setting_key && settingKeyLabel(change.setting_key, tt, te), change.target_name].filter(Boolean).join(' · ') : ''
  if (topic.value) return question.value ? questionText(question.value) : whose || (lines.value[0] ?? '')
  const detail = props.ask.detail ?? {}
  // Of an agent that is called in: whether it changes files. Its preset is a name of ours for that.
  if (partnerOf(props.ask)) return has(`kinds.asks.${detail.preset}`) ? t(`kinds.asks.${detail.preset}`) : ''
  const said = [detail.reason, detail.description].find((each): each is string => typeof each === 'string' && each.trim() !== '')
  return hint.value ?? said ?? (look.value === 'words' || look.value === 'yesno' ? lines.value.slice(1).join('\n') : '')
})
const where = computed(() => {
  const dir = props.ask.detail?.cwd ?? props.ask.detail?.workdir
  return typeof dir === 'string' && dir ? t('ask.where', { path: dir }) : ''
})
/** The reason and the directory are said above, in their own places. */
const factsLeft = computed(() => facts.value.filter((fact) => !['reason', 'description', 'cwd', 'workdir', 'irreversible', ...(partnerOf(props.ask) ? ['by', 'preset'] : [])].includes(fact.name)))
const cautions = computed(() => [
  ...(outsider.value ? [t('kinds.asks.outside', { partner: outsider.value })] : []),
  ...(warning.value ? [warning.value] : []),
  ...(settingChange.value?.conflict_warnings ?? []).map((each) => settingConflictText(each, tt, te)),
  ...(settingChange.value?.restarts_session ? [tt('power.settings.warnings.restartsSession')] : []),
  ...(settingChange.value?.clears_recent_history ? [tt('power.settings.warnings.clearsRecentHistory')] : []),
  ...(form.personaDiffMissing.value ? [tt('power.settings.warnings.missingDiff')] : []),
])
/** The agent of another maker that is to be called in: it is not in our sandbox, and works on the user's account there. */
const outsider = computed(() => { const partner = partnerOf(props.ask); return partner && !isOurs({ name: String(props.ask.detail?.runtime ?? '') }) ? partner : '' })
/** It cannot be taken back, or changes who she is: never allowed for good. */
const final = computed(() => settingChange.value?.risk === 'persona' || props.ask.detail?.irreversible === true)
/** Not to be agreed to by an Enter that was meant for something else: it takes a press on the button, or going there with Tab. Red is for what is gone for good; a helper can be sent away again, so its button is only not lit. */
const grave = computed(() => final.value || Boolean(outsider.value))

// -- what is typed: a word to go with an answer, or the answer itself ------------------------------
const own = reactive<Record<string, boolean>>({})
const words = reactive<Record<string, string>>({})
const more = ref(false)
const field = ref<HTMLTextAreaElement | null>(null)
const writes = computed(() => look.value === 'words' || (question.value ? Boolean(own[question.value.id]) : false))
const typed = computed({
  get: () => (question.value ? words[question.value.id] ?? '' : reply.value),
  set: (value) => { if (question.value) words[question.value.id] = value; else reply.value = value },
})
const hasBody = computed(() => Boolean(why.value || cautions.value.length || whole.value || settingChange.value?.diffs.length || factsLeft.value.length || planText.value || question.value || writes.value))
const isOn = (value: string) => Boolean(question.value) && !own[question.value!.id] && isPicked(question.value!, value)
function openOwn() {
  if (!question.value) return
  own[question.value.id] = true
  void nextTick(() => field.value?.focus({ preventScroll: true }))
}
function choose(value: string) {
  const item = question.value
  if (!item || held.value) return
  const back = own[item.id]
  own[item.id] = false
  // Of one choice, the one that is picked stays picked when it is pressed again; so does what was picked before the own words.
  if (isPicked(item, value) && (!item.multi || back)) return
  pick(item, value, true)
}

// -- the buttons -----------------------------------------------------------------------------------
const answered = (id: string) => (own[id] ? Boolean(words[id]?.trim()) : Boolean(form.picked.value[id]?.length))
const last = computed(() => page.value >= pages.value - 1)
const allow = computed(() => (permissionOptions.value.includes('once') ? 'once' : permissionOptions.value.find((each) => each !== 'deny') ?? 'once'))
const mainReady = computed(() => {
  if (look.value === 'permit') return mayChoose(allow.value)
  if (look.value === 'yesno') return true
  const item = question.value
  // A plan that is folded away is not agreed to; sent back it may be. Words may agree to it as well.
  if (!item) return !planBlocked.value && Boolean(reply.value.trim())
  if (!answered(item.id)) return false
  if (own[item.id]) return !planBlocked.value
  const at = item.options.findIndex((option) => isPicked(item, option.value || option.label))
  return at < 0 || !isPlanOptionBlocked(item.options[at]!, at, item.options.length)
})
const mainWord = computed(() => {
  if (look.value === 'permit') return isSelfSetting.value ? t('ask.apply') : choiceLabel(props.ask, allow.value, tt, te)
  if (look.value === 'yesno') return t('ask.yes')
  return t(last.value ? 'ask.answer' : 'ask.next')
})
const refuseWord = computed(() => {
  if (look.value === 'permit') return permissionOptions.value.includes('deny') ? choiceLabel(props.ask, 'deny', tt, te) : ''
  return look.value === 'yesno' ? t('ask.no') : ''
})
const others = computed(() => {
  if (look.value !== 'permit') return []
  const order = ['session', 'always']
  const list: { id: string; name: string; about: string; run: () => void }[] = permissionOptions.value
    // Nothing that cannot be taken back is allowed for good.
    .filter((each) => each !== allow.value && each !== 'deny' && !isSelfSetting.value && !final.value)
    .sort((a, b) => order.indexOf(a) - order.indexOf(b))
    .map((each) => ({ id: each, name: choiceLabel(props.ask, each, tt, te), about: has(`ask.about.${each}`) && !fromHost.value ? t(`ask.about.${each}`) : '', run: () => form.choose(each) }))
  if (!fromHost.value) list.push({ id: 'stop', name: t('ask.denyAndStop'), about: '', run: () => void give({ choice: 'deny', note: reply.value.trim() || undefined }, true) })
  return list
})
function main() {
  if (!mainReady.value || held.value) return
  if (look.value === 'permit') form.choose(allow.value)
  else if (look.value === 'yesno') confirm(true)
  else if (look.value === 'words') form.send()
  else if (!last.value) page.value += 1
  else void give(everything())
}
function refuse() {
  if (look.value === 'permit') form.choose('deny')
  else confirm(false)
}
/** What was picked, and what was written where nothing offered would do: one text for all, by the questions' numbers. */
function everything(): GivenAnswer {
  const selected: Record<string, string[]> = {}
  const said: string[] = []
  questions.value.forEach((item, index) => {
    if (own[item.id]) said.push(pages.value > 1 ? `${index + 1}. ${(words[item.id] ?? '').trim()}` : (words[item.id] ?? '').trim())
    else selected[item.id] = form.picked.value[item.id] ?? []
  })
  return { selected, text: said.join('\n') }
}

async function give(given: GivenAnswer, andStop = false) {
  if (busy.value) return
  const id = mine()
  going.add(id)
  error.value = ''
  try {
    await props.answer(given, andStop)
  } catch (failure) {
    error.value = describeAnswerError(failure, tt, te)
  } finally {
    going.delete(id)
  }
}

// -- the keyboard ----------------------------------------------------------------------------------
const card = ref<HTMLElement | null>(null)
const enterKey = useEnterKey()
/** Where the last Enter went down: one that opened a field is let go in there as well, and sends nothing. */
let pressedIn: EventTarget | null = null
const fieldUp = (event: KeyboardEvent) => { if (pressedIn === event.target) enterKey.up(() => { if (!grave.value) main() }) }
let deafUntil = 0
function onKey(event: KeyboardEvent) {
  if (event.key === 'Enter') pressedIn = event.target
  // Typed on from the input that was here a moment ago: not meant for what took its place.
  if (Date.now() < deafUntil) { event.preventDefault(); return }
  if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return
  const target = event.target as HTMLElement
  const inField = target instanceof HTMLTextAreaElement
  if (event.key === 'Escape') {
    if (more.value) more.value = false
    else if (refuseWord.value && !held.value) refuse()
    else return
    event.preventDefault()
    event.stopPropagation()
  } else if (event.key === 'Enter' && inField) {
    // Let go of, it sends (see the field): it breaks no line, unless with Shift.
    if (!event.shiftKey) event.preventDefault()
  } else if (event.key === 'Enter' && !(target instanceof HTMLButtonElement)) {
    event.preventDefault()
    if (!grave.value) main()
  } else if (!inField && /^[1-9]$/.test(event.key) && question.value) {
    const at = Number(event.key) - 1
    const option = question.value.options[at]
    if (!option || held.value || isPlanOptionBlocked(option, at, question.value.options.length)) return
    event.preventDefault()
    choose(option.value || option.label)
  }
}
/**
 * Somebody uses the keys somewhere else: types there, or goes through the page by them. They stay there: the next Enter
 * is not meant for a question that was not looked at yet. What was pressed with the mouse has them for nothing.
 */
function keysTaken() {
  const at = document.activeElement
  return Boolean(at?.matches(':focus-visible')) && !card.value?.parentElement?.contains(at)
}
const refusal = ref<HTMLButtonElement | null>(null)
/** On the card; where an Enter must not agree, on the button that refuses. */
const focusCard = () => { if (!keysTaken()) (grave.value && refusal.value && !refusal.value.disabled ? refusal.value : card.value)?.focus({ preventScroll: true }) }
// Right after another question the buttons are held back for a moment, and cannot be gone to before that is over.
watch(held, (now) => { if (!now && document.activeElement === card.value) focusCard() }, { flush: 'post' })
function take() {
  deafUntil = Date.now() + props.quiet
  focusCard()
}
onMounted(take)
watch(() => props.ask.id, () => {
  page.value = 0
  more.value = false
  error.value = ''
  for (const key of Object.keys(own)) delete own[key]
  for (const key of Object.keys(words)) delete words[key]
  void nextTick(take)
})
watch(page, () => void nextTick(focusCard))
defineExpose({ focus: () => card.value?.focus({ preventScroll: true }) })
</script>

<style scoped>
.ask {
  position: relative; padding: 16px 18px 14px; border: var(--nk-stroke) solid var(--nk-line-strong); border-radius: var(--nk-r-card); outline: none;
  background: var(--nk-surface-solid); box-shadow: var(--nk-shadow-2);
}
.ask__head { display: flex; align-items: center; gap: 10px; }
.ask__x { flex: none; margin: -6px -8px -6px auto; }
.ask__aside + .ask__x { margin-inline-start: 0; }
.ask__title { min-width: 0; margin: 0; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); overflow-wrap: anywhere; }
.ask__aside { flex: none; margin-inline-start: auto; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.ask__body { display: grid; grid-template-columns: minmax(0, 1fr); row-gap: 10px; max-height: min(46vh, 420px); margin: 8px -18px 0 0; padding: 0 18px 0 38px; overflow-y: auto; }
.ask__why { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: pre-line; overflow-wrap: anywhere; }
.ask__caution { display: flex; gap: 8px; margin: 0; color: var(--nk-warn); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.ask__sign { width: 16px; height: 16px; margin-top: 2px; }
.ask__whole > .nk-code__body { max-height: 200px; }
.ask__whole > .nk-code__foot { margin: -4px 0 0; font-family: var(--nk-font-mono); letter-spacing: 0; }
.ask__facts, .ask__changes { display: grid; row-gap: 4px; margin: 0; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.ask__facts > div, .ask__changes > div { display: flex; gap: 12px; }
.ask dt { flex: none; color: var(--nk-ink-3); }
.ask dd { min-width: 0; margin: 0; color: var(--nk-ink); overflow-wrap: anywhere; white-space: pre-line; }
.ask__changes dd { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.ask__changes del { color: var(--nk-ink-3); }
.ask__changes ins { color: var(--nk-primary-ink); text-decoration: none; }
.ask__to { width: 14px; height: 14px; color: var(--nk-ink-3); }
.ask__fold { display: inline-flex; align-items: center; gap: 8px; justify-self: start; padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.ask__chev { width: 14px; height: 14px; stroke-width: 2; transition: rotate var(--nk-t-base) var(--nk-ease); }
.ask__chev.is-open { rotate: 90deg; }
.ask__plan { max-height: 260px; overflow-y: auto; padding: 12px 16px; border-radius: var(--nk-r-ctl); background: var(--nk-code-bg); }
.ask__plan :deep(.prose) { font-size: var(--nk-fs-sm); line-height: 1.7; }
.ask__options { display: grid; row-gap: 2px; margin-left: -10px; }
.ask__others { display: grid; row-gap: 2px; padding: 10px 0 2px 28px; }
.ask__others > .ask__field { width: calc(100% - 10px); margin: 6px 0 0 10px; }
.opt {
  display: flex; align-items: center; gap: 12px; width: 100%; min-height: 38px; padding: 7px 10px; border: 0; border-radius: var(--nk-r-row); background: none;
  cursor: pointer; text-align: start; color: var(--nk-ink); transition: background var(--nk-t-fast) var(--nk-ease);
}
.opt:is(:hover, :focus-visible):not(:disabled) { background: var(--nk-primary-soft); }
.opt:disabled { cursor: default; opacity: .5; }
.opt[aria-checked="true"] { background: color-mix(in srgb, var(--nk-primary) 10%, transparent); }
.opt__text { display: grid; row-gap: 2px; min-width: 0; }
.opt__name { font: var(--nk-type-hint); font-size: var(--nk-fs-md); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.ask__others .opt__name { font-size: var(--nk-fs-sm); }
.opt__about { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); overflow-wrap: anywhere; }
.opt .nk-pawmark { flex: none; width: 20px; height: 20px; }
.opt__star { display: grid; flex: none; place-items: center; width: 20px; height: 20px; border: var(--nk-stroke) solid var(--nk-edge); border-radius: 50%; color: transparent; }
.opt__star .nk-star { width: 11px; height: 11px; }
[aria-checked="true"] > .opt__star { border-color: transparent; background: var(--nk-lit); color: var(--nk-on-lit); box-shadow: var(--nk-lit-glow); }
.opt__pen { width: 16px; height: 16px; margin: 0 2px; color: var(--nk-ink-3); }
.opt--own .opt__name { color: var(--nk-ink-2); }
.opt > kbd { margin-inline-start: auto; }
.ask__field {
  width: 100%; max-height: 30vh; padding: 8px 14px; resize: none; field-sizing: content; border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-ctl); outline: none;
  background: transparent; color: var(--nk-ink); font: var(--nk-fw-text) var(--nk-fs-md)/1.6 var(--nk-font); letter-spacing: var(--nk-track);
}
.ask__field:focus { border-color: var(--nk-primary); box-shadow: 0 0 0 3px var(--nk-primary-soft); }
.ask__field::placeholder { color: var(--nk-ink-3); opacity: 1; }
.ask__acts { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin: 14px 0 0 38px; }
.ask__keys { display: inline-flex; gap: 14px; margin-inline-start: auto; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.ask__error { color: var(--nk-danger); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.ask__caret { width: 11px; height: 11px; stroke-width: 2.2; transition: rotate var(--nk-t-base) var(--nk-ease); }
.ask__caret.is-open { rotate: 180deg; }
.ask kbd { padding: 2px 6px; border-radius: 5px; background: var(--nk-code-bg); color: var(--nk-ink-2); font: 400 11px/1.3 var(--nk-font-mono); letter-spacing: 0; }
.textlink { display: inline-flex; align-items: center; gap: 6px; padding: 4px 2px; border: 0; background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); }
.textlink:hover:not(:disabled) { color: var(--nk-hover-ink); }
@media (prefers-reduced-motion: reduce) { .ask__chev, .ask__caret, .opt { transition: none; } }
</style>
