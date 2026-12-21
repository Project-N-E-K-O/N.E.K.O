<template>
  <section class="growth" data-testid="growth-pane">
    <div class="head">
      <LevelBadge :level="growth.level" bar />
      <strong v-if="growth.title" class="title" data-testid="growth-title">{{ badgeName(growth.title) }}</strong>
      <span class="muted" data-testid="growth-next">{{ toNext }}</span>
    </div>

    <ul class="stats" data-testid="growth-stats">
      <li v-for="name in STATS" :key="name" :data-stat="name" :title="howOf(name)">
        <span class="name">{{ t(`power.space.growth.stats.${name}.name`) }}</span>
        <span class="track" aria-hidden="true"><span v-if="growth.stats[name].value !== null" class="fill" :style="{ width: `${growth.stats[name].value}%` }" /></span>
        <span class="value" :class="{ unknown: growth.stats[name].value === null }">{{ valueOf(name) }}</span>
        <span class="muted how">{{ howOf(name) }}</span>
      </li>
    </ul>

    <p class="facts muted" data-testid="growth-facts">
      <span v-for="fact in facts" :key="fact">{{ fact }}</span>
    </p>

    <div v-if="growth.mastery.length" class="mastery-bar">
      <h4>{{ t('power.space.growth.mastery') }}</h4>
      <p class="chips" data-testid="growth-mastery">
        <span v-for="item in growth.mastery" :key="item.preset" class="chip" :data-preset="item.preset">
          {{ t('power.space.growth.masteryItem', { kind: kindName(item.preset), count: item.done }) }}
        </span>
      </p>
    </div>

    <details class="badges-disclosure" :open="growth.badges.length > 0">
      <summary class="badges-summary">
        <span class="badges-summary__label">{{ t('power.space.growth.badges') }}</span>
        <span class="badges-summary__count">{{ growth.badges.length }} / {{ BADGES.length }}</span>
        <NekoIcon :icon="iconChevDown" class="badges-summary__caret" />
      </summary>
      <ul class="badges" data-testid="growth-badges">
        <li v-for="name in BADGES" :key="name" :data-badge="name" :class="{ earned: earned.has(name) }" :data-earned="earned.has(name)">
          <strong class="badge-name">{{ badgeName(name) }}</strong>
          <span class="muted">{{ t(`power.space.growth.badge.${name}.how`) }}</span>
          <span v-if="!earned.has(name)" class="muted not-yet">{{ t('power.space.growth.notYet') }}</span>
        </li>
      </ul>
    </details>
  </section>
</template>

<script setup lang="ts">
import { iconChevDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { FamiliarGrowth } from '@/api/console'
import LevelBadge from '../LevelBadge.vue'

/**
 * How far one familiar has come and how it works: its level, four shares of the things it did,
 * how long one usually takes it, what it did as which kind, and what it has earned. Every number
 * is counted by the host from what is on record; a share of too few things is said to be unknown.
 */
const props = defineProps<{ growth: FamiliarGrowth }>()
const { t, te, locale } = useI18n()
const STATS = ['reliable', 'clean', 'independent', 'social'] as const
/** Everything there is to earn, the one that stands highest first (the host's order). */
const BADGES = ['streak_10', 'veteran', 'team_player', 'flawless', 'versatile', 'traveler', 'marathon', 'streak_5', 'comeback', 'first_job'] as const

const earned = computed(() => new Set(props.growth.badges))
const toNext = computed(() => t('power.space.growth.toNext', {
  count: Math.max(props.growth.level.next - props.growth.level.done, 0),
  level: props.growth.level.level + 1,
}))

function valueOf(name: (typeof STATS)[number]): string {
  const value = props.growth.stats[name].value
  return value === null ? t('power.space.growth.unknown') : `${value}%`
}
/** Where the share comes from: how many of how many; for one of too few, that it says nothing yet. */
function howOf(name: (typeof STATS)[number]): string {
  const share = props.growth.stats[name]
  if (share.value === null) return t('power.space.growth.unknownHint')
  return t(`power.space.growth.stats.${name}.how`, { part: share.part, of: share.of })
}
function badgeName(name: string): string {
  const key = `power.space.growth.badge.${name}.name`
  return te(key) ? t(key) : name
}
function kindName(preset: string): string {
  const key = `power.home.presets.${preset}`
  return te(key) ? t(key) : preset
}
/** A length of time in the largest unit that leaves a whole number of at least one. */
function span(seconds: number): string {
  if (seconds < 90) return t('power.space.growth.seconds', { count: Math.max(Math.round(seconds), 1) })
  if (seconds < 5400) return t('power.space.growth.minutes', { count: Math.round(seconds / 60) })
  // (Tenths of an hour, written as the language writes a fraction: 1.5 here is 1,5 there.)
  const hours = new Intl.NumberFormat(locale.value, { maximumFractionDigits: 1 }).format(Math.round(seconds / 360) / 10)
  return t('power.space.growth.hours', { count: hours })
}
const facts = computed(() => {
  const said: string[] = []
  const growth = props.growth
  if (growth.pace_seconds !== null && growth.pace_seconds > 0) said.push(t('power.space.growth.pace', { time: span(growth.pace_seconds) }))
  if (growth.streak > 0) said.push(t('power.space.growth.streak', { count: growth.streak }))
  if (growth.best_streak > growth.streak) said.push(t('power.space.growth.bestStreak', { count: growth.best_streak }))
  if (growth.projects > 0) said.push(t('power.space.growth.projects', { count: growth.projects }))
  said.push(t('power.space.growth.days', { count: growth.days }))
  return said
})
</script>

<style scoped>
/* Frameless hairline section (eliminates card-inside-card nesting) */
.growth {
  margin-bottom: var(--nk-s-4);
  padding-bottom: var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
}

.growth h4 {
  margin: 0;
  font: var(--nk-type-note);
  letter-spacing: calc(var(--nk-ls, 1) * .12em);
  font-weight: 500;
  color: var(--nk-ink-3);
}

.head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-3);
}

.title {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-primary-ink);
}

.muted {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.stats {
  list-style: none;
  margin: var(--nk-s-4) 0 0;
  padding: 0;
  display: grid;
  gap: var(--nk-s-2);
}

.stats li {
  display: grid;
  grid-template-columns: 5.5em minmax(80px, 180px) 5.5em minmax(0, 1fr);
  align-items: center;
  gap: var(--nk-s-3);
  font-size: var(--nk-fs-sm);
}

.name {
  font-weight: 500;
  color: var(--nk-ink);
}

.track {
  height: 6px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-groove);
  overflow: hidden;
}

.track .fill {
  display: block;
  height: 100%;
  border-radius: var(--nk-r-pill);
  background: var(--nk-primary);
}

.value {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  color: var(--nk-ink);
}

.value.unknown {
  font-family: var(--nk-font);
  font-weight: 400;
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-xs);
}

/* Pure typography inline facts bar (CSS ::before separator preserves exact textContent) */
.facts {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-1) var(--nk-s-2);
  margin-top: var(--nk-s-3);
}

.facts span + span::before {
  content: "·";
  margin-right: var(--nk-s-2);
  color: var(--nk-ink-3);
}

/* De-pillified mastery line */
.mastery-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--nk-s-1) var(--nk-s-3);
  margin-top: var(--nk-s-3);
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-1) var(--nk-s-2);
  margin: 0;
}

.chip {
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  color: var(--nk-ink);
}

.chip + .chip::before {
  content: "·";
  margin-right: var(--nk-s-2);
  color: var(--nk-ink-3);
  font-weight: 400;
}

/* Lightweight native <details> disclosure for achievements */
.badges-disclosure {
  margin-top: var(--nk-s-3);
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.badges-summary {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-1) 0;
  list-style: none;
  cursor: pointer;
  user-select: none;
  border-radius: var(--nk-r-mark);
}

.badges-summary::-webkit-details-marker {
  display: none;
}

.badges-summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

.badges-summary__label {
  font: var(--nk-type-note);
  letter-spacing: calc(var(--nk-ls, 1) * .12em);
  font-weight: 500;
  color: var(--nk-ink-2);
}

.badges-summary__count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink-3);
}

.badges-summary__caret {
  margin-inline-start: auto;
  width: 14px;
  height: 14px;
  color: var(--nk-ink-3);
  transition: transform var(--nk-t-fast) var(--nk-ease);
}

.badges-disclosure[open] .badges-summary__caret {
  transform: rotate(180deg);
}

.badges {
  list-style: none;
  margin: var(--nk-s-2) 0 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: var(--nk-s-2);
}

.badges li {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--nk-s-2) var(--nk-s-3);
  border-left: 2px solid var(--nk-line);
  border-radius: 0 var(--nk-r-row) var(--nk-r-row) 0;
  font-size: var(--nk-fs-sm);
  opacity: 0.62;
}

.badges li.earned {
  border-left: 3px solid var(--nk-primary);
  background: var(--nk-surface-2);
  opacity: 1;
}

.badge-name {
  font-weight: 500;
  color: var(--nk-ink);
}

.not-yet {
  color: var(--nk-ink-3);
}

@media (max-width: 640px) {
  .stats li {
    grid-template-columns: 5em 1fr 4.5em;
  }

  .how {
    grid-column: 1 / -1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .badges-summary__caret {
    transition: none;
  }
}
</style>
