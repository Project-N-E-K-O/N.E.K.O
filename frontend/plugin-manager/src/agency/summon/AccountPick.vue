<template>
  <div class="nk-card accounts" role="radiogroup" :aria-label="t('kinds.account.pick')">
    <div class="accounts__head"><span>{{ t('kinds.account.pick') }}</span><small v-if="meters.length">{{ t(meters.every((meter) => hoursOf(meter.window) === 168) ? 'kinds.account.left' : 'kinds.page.left') }}</small></div>
    <button
      v-for="each in accounts" :key="each.id" type="button" role="radio" class="accounts__row" :aria-checked="each.id === modelValue" :disabled="!usable(each)" :data-account="each.id"
      @click="emit('update:modelValue', each.id)"
    >
      <span class="accounts__pick"><i class="nk-star" /></span>
      <span class="accounts__name" :title="accountName(each, words)">{{ accountName(each, words) }}</span>
      <small v-if="each.model && usable(each)" class="accounts__model" :title="each.model">{{ each.model }}</small>
      <span class="accounts__using">{{ usingWords(each, words) }}</span>
      <span v-if="!usable(each)" class="accounts__out" :title="outWords(each)">{{ outWords(each) }}</span>
      <span v-else-if="mainMeter(each)" class="accounts__left"><LeftBar :left="leftIn(mainMeter(each)!)" :low="isNearly(mainMeter(each)!)" /><b class="nk-num">{{ leftIn(mainMeter(each)!) }}%</b></span>
    </button>
  </div>
</template>

<script setup lang="ts">
import LeftBar from '../components/LeftBar.vue'
import { useWords } from '../words'
import { computed } from 'vue'
import { accountName, backWords, hostAmiss, hoursOf, isNearly, leftIn, mainMeter, spentUntil, usable, usingWords } from './accounts'
import type { KindAccount } from './accounts'

/** Which of the user's sign-ins it works with: chosen here, looked after on the kind's own page. */
const props = defineProps<{ accounts: readonly KindAccount[]; modelValue: string | null }>()
const emit = defineEmits<{ 'update:modelValue': [id: string] }>()
const words = useWords()
const { t } = words
/** What stands beside them: of the week only where that is what all of them count by. */
const meters = computed(() => props.accounts.flatMap((each) => mainMeter(each) ?? []))
function outWords(each: KindAccount) {
  const spent = spentUntil(each)
  if (hostAmiss(each)) return t(`trouble.why.${each.code}`)
  if (!spent && each.login === 'key') return t('kinds.page.badKey')
  if (!spent) return t(`kinds.account.${each.state === 'signing_in' ? 'signingIn' : 'signin'}`)
  return spent.at ? t('kinds.account.out', { when: backWords(spent.at, words) }) : t('kinds.account.outNow')
}
</script>

<style scoped>
.accounts { box-sizing: border-box; width: 100%; padding: 12px 18px 6px; }
.accounts__head { display: flex; align-items: baseline; gap: 8px; height: 24px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.accounts__head small { margin-inline-start: auto; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.accounts__row { display: flex; align-items: center; gap: 12px; width: 100%; height: 42px; padding: 0; border: 0; background: none; cursor: pointer; text-align: start; }
.accounts__row + .accounts__row { box-shadow: 0 -1px 0 color-mix(in srgb, var(--nk-line) 45%, transparent); }
.accounts__pick { display: grid; flex: none; place-items: center; width: 20px; height: 20px; border-radius: 50%; box-shadow: inset 0 0 0 1.5px var(--nk-line-strong); color: transparent; }
.accounts__pick .nk-star { width: 11px; height: 11px; }
.accounts__row[aria-checked="true"] .accounts__pick { background: var(--nk-lit); box-shadow: var(--nk-lit-glow); color: var(--nk-on-lit); }
.accounts__name { flex: 0 1 auto; min-width: 3em; overflow: hidden; text-overflow: ellipsis; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); white-space: nowrap; }
.accounts__model { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.accounts__using { flex: none; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.accounts__left { --left-w: 52px; display: inline-flex; flex: none; align-items: center; gap: 6px; margin-inline-start: auto; color: var(--nk-ink); font: var(--nk-type-value); }
.accounts__left b { min-width: 34px; font-weight: 500; text-align: end; }
/* Why is what gives way, down to a few words: which one it is has to be read first. All of it is in its title. */
.accounts__out { flex: 0 99999 auto; min-width: 5em; overflow: hidden; text-overflow: ellipsis; margin-inline-start: auto; text-align: end; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.accounts__row:disabled { cursor: default; }
.accounts__row:disabled .accounts__pick { opacity: .45; }
.accounts__row:disabled .accounts__name { flex: 0 1 auto; min-width: 3em; overflow: hidden; text-overflow: ellipsis; color: var(--nk-ink-3); }
.accounts__row:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: -2px; border-radius: var(--nk-r-row); }
</style>
