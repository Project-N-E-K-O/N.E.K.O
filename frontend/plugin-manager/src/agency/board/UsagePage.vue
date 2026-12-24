<template>
  <div class="usage" data-page-scroll data-testid="agency-usage">
    <div class="usage__stage" :class="{ 'usage__stage--first': !more }">
      <template v-if="!more">
        <header class="usage__title"><h1>{{ t('board.usage.title') }}</h1><span>{{ span }}</span></header>
        <p v-if="failure" class="usage__bad" role="status"><span>{{ describeConsoleError(failure, tt, te) }}</span><button type="button" class="nk-btn nk-btn--secondary nk-btn--sm" @click="read"><span>{{ t('board.usage.again') }}</span></button></p>
        <template v-else-if="usage">
          <div class="nk-statepill usage__pill" :data-kind="pill.kind" data-testid="usage-pill">
            <span class="nk-statepill__seal"><NekoIcon :icon="pill.icon" /></span><span class="nk-statepill__sep" />
            <strong class="nk-statepill__title">{{ pill.title }}</strong>
            <span v-if="pill.said" class="nk-statepill__status" :data-kind="pill.dot"><i class="nk-statepill__dot" /><span>{{ pill.said }}</span></span>
          </div>
          <HourGrid class="usage__grid" :days="usage.days" :total="usage.total" :star="her.star" :hint="usage.total.requests ? '' : t('board.usage.nothingSaid')" />
          <footer class="usage__foot">
            <button v-if="usage.kinds.length" type="button" class="nk-quietlink" data-testid="usage-more" @click="go(true)">{{ t('board.usage.more') }}<NekoIcon :icon="iconChevRight" /></button>
            <AgencyGuide class="usage__her" :say="her.say" :action="her.to ? t('board.usage.look') : ''" small="(max-height: 700px)" @act="her.to && emit('open', her.to)" />
          </footer>
        </template>
      </template>
      <template v-else>
        <header class="nk-screenhead usage__back"><button type="button" class="nk-winbtn" :aria-label="t('board.usage.back')" :title="t('board.usage.back')" data-testid="usage-back" @click="go(false)"><NekoIcon :icon="iconChevLeft" /></button><h1 class="nk-screenhead__title">{{ t('board.usage.more') }}</h1><span class="usage__span">{{ t('board.usage.span', { count: DAYS }) }}</span></header>
        <NavPage class="usage__pages" :items="[{ id: 'usage-kinds', label: t('board.usage.kinds') }, { id: 'usage-requests', label: t('board.usage.each') }]" :label="t('board.usage.more')">
          <section id="usage-kinds" class="usage__part">
            <header><h2>{{ t('board.usage.kinds') }}</h2><span class="usage__key"><i v-for="outcome in (['done', 'failed', 'quiet'] as const)" :key="outcome" :data-outcome="outcome">{{ t(`board.usage.outcomes.${outcome}`) }}</i></span></header>
            <p v-if="failure" class="usage__bad" role="status"><span>{{ describeConsoleError(failure, tt, te) }}</span><button type="button" class="nk-btn nk-btn--secondary nk-btn--sm" @click="read"><span>{{ t('board.usage.again') }}</span></button></p>
            <template v-else-if="usage"><KindCard v-for="kind in usage.kinds" :key="kind.kind" :kind="kind" :days="usage.days" :daily="kind.kind === 'builtin' ? usage.daily : null" @go="emit('open', $event)" /></template>
          </section>
          <section id="usage-requests" class="usage__part">
            <header><h2>{{ t('board.usage.each') }}</h2></header>
            <RequestBars v-if="requests.length > 1" :requests="requests.slice(0, BARS)" />
            <RequestTable v-if="requests.length || !missed" :requests="requests" />
            <p v-if="missed" class="usage__bad" role="status" data-testid="usage-missed"><span>{{ describeConsoleError(missed, tt, te) }}</span><button type="button" class="nk-btn nk-btn--secondary nk-btn--sm" :disabled="reading" @click="older"><span>{{ t('board.usage.again') }}</span></button></p>
            <button v-else-if="next !== null" type="button" class="nk-btn nk-btn--secondary usage__older" :disabled="reading" data-testid="usage-older" @click="older"><span>{{ t('board.usage.older') }}</span></button>
          </section>
        </NavPage>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { iconChart, iconCheck, iconChevLeft, iconChevRight, iconClock, iconWarning } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import NavPage from '@/components/console/NavPage.vue'
import { describeConsoleError } from '@/components/power/powerFormat'
import HourGrid from './HourGrid.vue'
import KindCard from './KindCard.vue'
import RequestBars from './RequestBars.vue'
import RequestTable from './RequestTable.vue'
import { getRequests, getUsage } from './client'
import { againstBefore, brief, dayWords, heading, partOf } from './days'
import { amountWords, shareWords, standingOf } from './numbers'
import { clockOf, paceWords } from './pace'
import type { UsageOverview, UsageRequest } from './types'
import AgencyGuide from '../components/AgencyGuide.vue'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** How much all of them used lately. The first screen answers one question; who and what is behind it, one step on. */
const emit = defineEmits<{ open: [session: string] }>()
const DAYS = 7
const BARS = 60
const words = useWords()
const { t } = words
const { t: tt, te, locale } = useI18n()
const route = useRoute()
const router = useRouter()
const now = useNow()
const more = computed(() => route.query.view === 'more')
const go = (on: boolean) => void router.push({ name: 'AgencyUsage', query: on ? { view: 'more' } : {} })

const usage = shallowRef<UsageOverview | null>(lately)
const failure = shallowRef<unknown>(null)
const requests = shallowRef<UsageRequest[]>([])
/** Why there are no more of them, where that is no end of them. */
const missed = shallowRef<unknown>(null)
const next = ref<number | null>(null)
const reading = ref(false)
async function read() {
  try {
    usage.value = lately = await getUsage(DAYS)
    failure.value = null
  } catch (reason) {
    if (!usage.value) failure.value = reason
  }
}
async function older() {
  if (reading.value) return
  reading.value = true
  try {
    const page = await getRequests({ days: DAYS, limit: BARS, ...(next.value !== null && { before: next.value }) })
    requests.value = [...requests.value, ...page.requests]
    next.value = page.next
    missed.value = null
  } catch (reason) {
    missed.value = reason
  } finally {
    reading.value = false
  }
}
/** While it is looked at, now and then: it is about days, not moments. */
const EVERY_MS = 60_000
let timer: ReturnType<typeof setInterval> | null = null
onMounted(() => {
  void read()
  if (more.value) void older()
  timer = setInterval(() => { if (!document.hidden) void read() }, EVERY_MS)
})
onBeforeUnmount(() => { if (timer) clearInterval(timer) })

/** Where there is so much for a day, whether it lasts; else whether it was more than before. What is not known is not lit. */
const pill = computed(() => {
  const { total, before, daily } = usage.value!
  const say = (amount: number) => amountWords(amount, locale.value)
  const standing = daily && standingOf(daily, now.value)
  // Nothing was used: whether it lasts is no question then.
  if (!total.requests && !standing?.share) return { kind: 'idle', dot: 'off', icon: iconChart, title: t(`board.usage.pill.${before.requests ? 'nothing' : 'never'}`), said: standing ? t('board.usage.wholeDay') : '' }
  if (standing && daily) {
    const said = t('board.usage.today', { share: shareWords(standing.share, locale.value), pace: paceWords(standing, daily, locale.value, words, true) })
    if (standing.state === 'gone') return { kind: 'wait', dot: 'warn', icon: iconClock, title: t('board.usage.pill.gone'), said: paceWords(standing, daily, locale.value, words, true) }
    if (standing.state === 'fast') return { kind: 'wait', dot: 'warn', icon: iconWarning, title: t('board.usage.pill.fast'), said }
    return { kind: 'ok', dot: 'ok', icon: iconCheck, title: t(`board.usage.pill.${standing.state}`), said }
  }
  const against = againstBefore(usage.value!)
  const said = against === 'first' ? t('board.usage.firstWeek', { now: say(total.tokens) }) : t('board.usage.week', { now: say(total.tokens), before: say(before.tokens) })
  return { kind: 'idle', dot: 'off', icon: iconChart, title: t(`board.usage.pill.${against}`), said }
})
const span = computed(() => {
  const days = t('board.usage.span', { count: DAYS })
  // Where the pill speaks of today, how these days compare with those before is said here.
  const against = usage.value?.daily ? againstBefore(usage.value) : 'nothing'
  return ['more', 'less', 'same'].includes(against) ? t('board.usage.spanWith', { span: days, against: t(`board.usage.pill.${against}`) }) : days
})
/** Put together from the numbers: no model is asked. */
const her = computed(() => {
  const { peak, days, daily } = usage.value!
  // First what the user has to know: that there is nothing left today, and from when on there is again.
  const standing = daily && standingOf(daily, now.value)
  if (daily && standing?.state === 'gone') return { say: t('board.usage.her.gone', { time: clockOf(daily.resets_at, locale.value) }), to: null, star: null }
  if (!peak) return { say: t('board.usage.her.nothing'), to: null, star: null }
  const when = heading(t('board.usage.her.when', { day: dayWords(peak.day, days, locale.value, words, 'long'), part: t(`board.usage.parts.${partOf(peak.hour)}`) }), locale.value)
  return peak.commission
    ? { say: t('board.usage.her.peak', { when, title: brief(peak.commission.title, locale.value) }), to: peak.commission.session_id, star: peak }
    : { say: t('board.usage.her.peakOnly', { when }), to: null, star: peak }
})
</script>

<script lang="ts">
/** As it was read last: the second screen begins with it, and does not wait for the same numbers again. */
let lately: UsageOverview | null = null
</script>

<style scoped>
.usage { overflow-y: auto; }
.usage__stage { width: min(var(--console-stage-w), 100% - 80px); min-height: 100%; margin-inline: auto; padding: 0 0 40px; }
.usage__stage--first { display: grid; grid-template-rows: auto auto auto minmax(0, 1fr); padding-bottom: 20px; }
.usage__title { display: flex; align-items: baseline; gap: 16px; min-height: 62px; }
.usage__title h1 { margin: 0; color: var(--nk-ink); font: var(--nk-fw-thin) 42px/1.4 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .2em); }
.usage__title span, .usage__span { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .12em); }
.usage__pill { --nk-statepill-h: 104px; --nk-statepill-seal: 52px; --nk-statepill-title: var(--nk-fs-2xl); margin-top: 14px; background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); }
.usage__pill .nk-statepill__status { font-size: var(--nk-fs-md); letter-spacing: calc(var(--nk-ls) * .08em); }
.usage__grid { margin-top: 34px; }
.usage__bad { display: flex; align-items: center; gap: 16px; margin: 24px 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.usage__foot { display: flex; align-items: end; gap: 24px; min-height: 0; }
.usage__foot .nk-quietlink { margin-bottom: 14px; }
.usage__foot .usage__her { margin-inline-start: auto; }
.usage__her { --nk-guide-pet: 140px; --nk-guide-w: 470px; --nk-guide-font: var(--nk-fs-md); }
.usage__back { padding: 6px 0 22px; }
.usage__pages { grid-template-columns: var(--nav-w) minmax(0, 1fr); --nav-w: 150px; }
.usage__part { display: grid; grid-template-columns: minmax(0, 1fr); row-gap: 16px; padding-bottom: 52px; }
.usage__part > header { display: flex; align-items: baseline; justify-content: space-between; gap: 16px; }
.usage__part h2 { margin: 0; color: var(--nk-ink); font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track); }
.usage__key { display: inline-flex; gap: 16px; }
.usage__key i { display: inline-flex; align-items: center; gap: 7px; color: var(--nk-ink-2); font: var(--nk-type-note); font-style: normal; letter-spacing: var(--nk-type-note-track); }
.usage__key i::before { content: ""; width: 12px; height: 12px; border-radius: 4px; background: var(--nk-groove); }
.usage__key i[data-outcome="done"]::before { background: var(--nk-primary); }
.usage__key i[data-outcome="failed"]::before { background: linear-gradient(135deg, transparent calc(50% - 1px), var(--nk-surface-solid) 0, var(--nk-surface-solid) calc(50% + 1px), transparent 0), var(--nk-danger); }
.usage__older { justify-self: center; }
</style>
