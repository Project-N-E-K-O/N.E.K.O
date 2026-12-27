<template>
  <div class="box" :class="{ 'is-in': inside }" data-testid="composer" @focusin="inside = true" @focusout="inside = false">
    <textarea
      ref="field" v-model="text" class="box__field" rows="1" :placeholder="placeholder" :aria-label="placeholder" data-testid="composer-field"
      @keydown="onDown" @input="emit('typed')" @compositionstart="begin" @compositionend="whole"
    />
    <div class="box__bar">
      <PickMenu v-if="busy && ways.length > 1" :word="wayWord" :label="t('composer.how')" :picked="way" :items="ways" testid="composer-way" @pick="way = $event as Say" />
      <span v-else-if="busy" class="box__way">{{ wayWord }}</span>
      <span v-else-if="long" class="box__way is-heed" role="status" data-testid="composer-long">{{ t('composer.maybeLong') }}</span>
      <span class="box__end">
        <button v-if="stoppable" type="button" class="round" :disabled="stopping" :aria-label="t('composer.stop')" :title="t('composer.stop')" data-testid="composer-stop" @click="emit('stop')"><NekoIcon :icon="iconMediaStop" class="round__stop" /></button>
        <button ref="go" type="button" class="round round--send" :class="{ 'is-lit': ready }" :disabled="!ready" :aria-label="t('composer.send')" :title="t('composer.send')" data-testid="composer-send" @click="send"><NekoIcon :icon="iconArrowUp" class="round__up" /></button>
      </span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { iconArrowUp, iconMediaStop } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { nkFlash } from '@/motion/nkFlash'
import PickMenu from './PickMenu.vue'
import type { KindAbilities } from '../journal/types'
import { MOST, measured } from '../lengths'
import type { Say } from '../store'
import { useWords } from '../words'

/**
 * Where the user talks to a familiar. With nothing in hand, what is sent is a new thing for it to
 * do. At work it is a word in passing; it can be told to change course, or asked something beside
 * the work, where its kind can do that. What it cannot do is not offered. `stoppable`: at work, or put down as stopped with
 * something of it left open.
 */
const props = defineProps<{ name: string; busy: boolean; abilities: KindAbilities | null; stoppable: boolean; stopping: boolean; hint?: string }>()
const text = defineModel<string>({ required: true })
const emit = defineEmits<{ send: [text: string, how: Say | 'start']; stop: []; typed: [] }>()
const { t } = useWords()
const field = ref<HTMLTextAreaElement | null>(null)
const go = ref<HTMLButtonElement | null>(null)
const inside = ref(false)
const way = ref<Say>('tell')
const placeholder = computed(() => props.hint || t(`composer.placeholder.${props.busy ? way.value : 'start'}`, { name: props.name }))
const ways = computed(() => [
  // One that hears nothing while it is at work gets it once it is done: said so. Nothing more is offered where it is not known what it can do.
  { id: 'tell', name: t(props.abilities?.steer_mid_turn ? 'composer.tell' : 'composer.queue'), about: t(props.abilities?.steer_mid_turn ? 'composer.tellAbout' : 'composer.queueAbout') },
  ...(props.abilities?.redirect ? [{ id: 'redirect', name: t('composer.redirect'), about: t('composer.redirectAbout') }] : []),
  ...(props.abilities?.ephemeral_ask ? [{ id: 'aside', name: t('composer.aside'), about: t('composer.asideAbout') }] : []),
])
const wayWord = computed(() => (ways.value.find((each) => each.id === way.value) ?? ways.value[0]!).name)
watch(() => [props.busy, ways.value.map((each) => each.id).join()] as const, () => {
  if (!props.busy || !ways.value.some((each) => each.id === way.value)) way.value = 'tell'
})
const ready = computed(() => Boolean(text.value.trim()))
/** More than it is given at once, as far as can be told from here. It can be sent all the same: the host knows. */
const long = computed(() => !props.busy && measured(text.value.trim()) > MOST)
/** What was in it as a word began to be composed (Chinese, Japanese). Until that is picked the field takes in nothing else, and what it has then is taken for all there is. */
let composed: string | null = null
/** What was put behind that meanwhile: something the user took back may be here again at any time. */
let came = ''
/** Nobody has seen in less than this what turned up: a question that does is deaf to the keys for as long. */
const SEEN_MS = 600
/** What came last from elsewhere, behind what was there, and since when it stands there. */
let fresh = { text: '', at: 0 }
/** What of this nobody can have seen yet. They may be about to send what they wrote: this is not sent with it, and stays. */
const unseen = (all: string) => (performance.now() - fresh.at < SEEN_MS && all.endsWith(fresh.text) ? fresh.text : '')
watch(text, (now) => {
  const el = field.value
  if (!el || now === el.value) return
  if (composed !== null) {
    if (now.startsWith(composed)) came = now.slice(composed.length).replace(/^\n/, '')
    return
  }
  // What comes back has a line of its own. Something else in its place is gone on with at its end.
  const before = el.value && `${el.value}\n`
  if (!now.startsWith(before)) return
  fresh = { text: [unseen(el.value), now.slice(before.length)].filter(Boolean).join('\n'), at: performance.now() }
  if (document.activeElement !== el || !el.value) return
  // Whoever writes goes on where they were, and not behind what came.
  const { selectionStart, selectionEnd } = el
  void nextTick(() => el.setSelectionRange(selectionStart, selectionEnd))
})
function begin() {
  composed = text.value
}
function whole() {
  composed = null
  if (came) text.value = [field.value?.value, came].filter(Boolean).join('\n')
  came = ''
}
function send() {
  const back = unseen(text.value)
  const words = text.value.slice(0, text.value.length - back.length).trim()
  if (!words) return
  nkFlash(go.value)
  emit('send', words, props.busy ? way.value : 'start')
  text.value = back
  // Pressed twice, that does not send it either.
  fresh = { text: back, at: performance.now() }
  // The next word is a word in passing again: the other two are asked for each time.
  way.value = 'tell'
  field.value?.focus({ preventScroll: true })
}
function onDown(event: KeyboardEvent) {
  // The Enter that picks a word being composed (Chinese, Japanese) sends nothing.
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  // Held down, it goes on: what stays as the rest is sent would go as well, by and by.
  if (!event.repeat) send()
}
/** `asked`: the user wanted back what came just now. They look for it, unless they went on writing meanwhile. */
function focus(asked = false) {
  if (asked && document.activeElement !== field.value) fresh = { text: '', at: 0 }
  field.value?.focus({ preventScroll: true })
}
defineExpose({ focus })
</script>

<style scoped>
.box {
  border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-card); background: var(--nk-surface-solid); box-shadow: var(--nk-card-shadow);
  transition: border-color var(--nk-t-base) var(--nk-ease);
}
.box.is-in { border-color: var(--nk-line-strong); }
.box__field {
  display: block; width: 100%; min-height: 42px; max-height: 38vh; padding: 14px 18px 2px; resize: none; field-sizing: content; border: 0; outline: none; background: none;
  color: var(--nk-ink); font: var(--nk-fw-text) var(--nk-fs-md)/1.6 var(--nk-font); letter-spacing: var(--nk-track);
}
.box__field::placeholder { color: var(--nk-ink-3); opacity: 1; }
.box__bar { display: flex; align-items: center; min-height: 48px; padding: 4px 8px 8px 8px; }
.box__way { padding: 0 10px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .08em); }
.box__way.is-heed { color: var(--nk-warn); }
.box__end { display: flex; align-items: center; gap: 8px; margin-inline-start: auto; }
.round {
  position: relative; display: grid; place-items: center; width: 34px; height: 34px; padding: 0; border: 0; border-radius: 50%; background: none; cursor: pointer; color: var(--nk-ink-2);
  box-shadow: inset 0 0 0 var(--nk-stroke) var(--nk-line); transition: background var(--nk-t-base) var(--nk-ease), transform var(--nk-t-fast) var(--nk-ease), filter var(--nk-t-base) var(--nk-ease);
}
.round:hover:not(:disabled) { background: var(--nk-primary-soft); }
.round:active:not(:disabled) { transform: scale(var(--nk-press-sm)); }
.round:disabled { cursor: default; color: var(--nk-ink-3); }
.round__stop { width: 14px; height: 14px; }
.round--send { width: 36px; height: 36px; background: var(--nk-primary-soft); box-shadow: none; }
.round--send.is-lit { color: var(--nk-on-lit); background: var(--nk-lit); box-shadow: var(--nk-lit-shadow), var(--nk-lit-glow); }
.round--send.is-lit:hover { background: var(--nk-lit); filter: var(--nk-hover); }
.round__up { width: 18px; height: 18px; stroke-width: 2; }
@media (prefers-reduced-motion: reduce) { .box, .round { transition: none; } }
</style>
