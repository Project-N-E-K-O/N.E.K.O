<template>
  <div class="home" :class="{ 'home--low': low }" data-testid="agency-home">
    <header class="home__title"><h1>{{ t('home.now') }}</h1><span v-if="live.length">{{ t('home.count', { familiars: n('home.familiars', live.length), projects: n('home.projects', projects) }) }}</span></header>
    <div class="home__stage">
      <ColonyCanvas
        v-if="lands.length" class="home__colony" :lands="lands" :ask-id="null" :replaying="false" :note-for="noteFor"
        @open="(_land, id) => emit('open', id)" @pick-ask="emit('open', $event)" @ask="emit('open', $event)" @open-land="openLand"
      >
        <template #cat="{ id }"><KindTag :kind="kindById.get(id) ?? 'builtin'" class="home__tag" /></template>
      </ColonyCanvas>
      <AgencyGuide v-if="store.loaded && !store.failure" class="home__her" :say="word.say" :action="word.action" small="(max-height: 660px)" @act="act" />
      <p v-else-if="store.failure" class="home__failed" role="status">{{ describeConsoleError(store.failure, tt, te) }}</p>
    </div>
    <p class="home__lately"><template v-if="lately"><small>{{ agoWords(lately.last_active_at, now, words) }}</small><span>{{ t('home.lately', { name: lately.name, what: lately.doing }) }}</span></template></p>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useMediaQuery } from '@vueuse/core'
import ColonyCanvas from '@/components/power/colony/ColonyCanvas.vue'
import { originalProfession } from '@/components/power/colony/figure/familiarIdentity'
import type { ColonyMember, Territory } from '@/components/power/colony/members'
import { describeConsoleError } from '@/components/power/powerFormat'
import AgencyGuide from './components/AgencyGuide.vue'
import KindTag from './components/KindTag.vue'
import { agoWords } from './format'
import type { SessionRow } from './journal/types'
import { statusOf } from './sessions/status'
import { useAgencyStore } from './store'
import { useNow } from './useNow'
import { useWords } from './words'
import type { Said } from './words'

/** No familiar is chosen: the colony, and her saying in one sentence which of them to look at now. */
const emit = defineEmits<{ open: [session: string]; summon: [] }>()
const words = useWords()
const { t, n, said } = words
const { t: tt, te } = useI18n()
const store = useAgencyStore()
const now = useNow()
const low = useMediaQuery('(max-height: 660px)')

const live = computed(() => store.sessions.filter((row) => !row.archived))
const projects = computed(() => new Set(live.value.map((row) => row.project).filter(Boolean)).size)
const kindById = computed(() => new Map(live.value.map((row) => [row.id, row.runtime])))

const costumes = computed(() => new Map(live.value.map((row) => [row.id, { id: row.id, avatar: row.avatar, preset: row.preset, parent: row.parent_id }])))
const member = (row: SessionRow): ColonyMember => ({
  id: row.id, name: row.name, avatar: row.avatar, profession: originalProfession(costumes.value.get(row.id)!, costumes.value), leader: row.leader,
  parent: row.parent_id, look: row.unlanded && row.state !== 'waiting_user' ? 'unlanded' : row.state, said: '', hidden: false, doing: row.doing,
  ask: row.ask, commission: row.commission?.id ?? null,
})
const lands = computed<Territory[]>(() => {
  const by = new Map<string, ColonyMember[]>()
  const loose: ColonyMember[] = []
  for (const row of live.value) {
    if (row.project) by.set(row.project, [...(by.get(row.project) ?? []), member(row)])
    else loose.push(member(row))
  }
  const made: Territory[] = [...by].map(([name, members]) => ({ key: `project:${name}`, name, loose: false, members }))
  if (loose.length) made.push({ key: 'loose', name: t('groups.loose'), loose: true, members: loose })
  return made
})
/** How a group stands, beside its name: the most pressing thing, said as the list on the left says it. */
function noteFor(key: string) {
  const mine = live.value.filter((row) => (row.project ? `project:${row.project}` : 'loose') === key).map((row) => ({ row, status: statusOf(row) }))
  const with_ = (status: string) => mine.filter((each) => each.status === status)
  const [waiting] = with_('waiting')
  if (waiting) return t('home.tag.waits', { name: waiting.row.name })
  const [failed] = with_('failed')
  if (failed) return t('home.tag.stuck', { name: failed.row.name })
  const busy = with_('working').length + with_('helpers').length
  if (busy) return n('home.tag.busy', busy)
  if (with_('unread').length) return n('home.tag.done', with_('unread').length)
  return t(mine.every((each) => each.status === 'asleep') ? 'status.asleep' : 'status.idle')
}
/** A project's name leads to the one of it that moved last. */
function openLand(key: string) {
  const name = key.slice('project:'.length)
  const last = live.value.filter((row) => row.project === name).sort((a, b) => b.last_active_at - a.last_active_at)[0]
  if (last) emit('open', last.id)
}

// -- what she says: put together from how things stand, no model is asked --------------------------
const first = (rows: SessionRow[]) => [...rows].sort((a, b) => a.last_active_at - b.last_active_at)[0]!
const word = computed<{ say: string | Said[]; action: string; to: string | null }>(() => {
  const waiting = live.value.filter((row) => statusOf(row) === 'waiting')
  const look = t('home.look')
  if (waiting.length === 1) return { say: said('home.her.oneWaits', { name: waiting[0]!.name }), action: look, to: waiting[0]!.id }
  if (waiting.length) return { say: said('home.her.manyWait', {}, waiting.length), action: look, to: first(waiting).id }
  const failed = live.value.filter((row) => statusOf(row) === 'failed')
  if (failed.length) return { say: said('home.her.failed', { name: first(failed).name }), action: look, to: first(failed).id }
  if (!live.value.length) return { say: t('home.her.nobody'), action: t('shell.summon'), to: null }
  const busy = live.value.filter((row) => ['working', 'helpers'].includes(statusOf(row))).length
  if (busy === live.value.length) return { say: t('home.her.busy'), action: '', to: null }
  if (busy) return { say: said('home.her.someBusy', {}, busy), action: t('shell.summon'), to: null }
  return { say: t('home.her.idle'), action: t('shell.summon'), to: null }
})
function act() {
  if (word.value.to) emit('open', word.value.to)
  else emit('summon')
}
/** The last one that said something, of those that are done with it. */
const lately = computed(() => live.value.filter((row) => row.doing && ['idle', 'unread', 'asleep'].includes(statusOf(row))).sort((a, b) => b.last_active_at - a.last_active_at)[0] ?? null)
</script>

<style scoped>
.home { display: grid; grid-template-rows: auto minmax(0, 1fr) auto; grid-template-columns: minmax(0, 1fr); width: 100%; max-width: 1200px; margin-inline: auto; padding: 0 40px 20px; overflow: hidden; }
.home__title { display: flex; align-items: baseline; gap: 16px; min-height: 62px; }
.home__title h1 { margin: 0; color: var(--nk-ink); font: var(--nk-fw-thin) 42px/1.4 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .2em); }
.home__title span { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .12em); }
.home__stage { position: relative; display: grid; grid-template-columns: minmax(0, 1fr) 300px; column-gap: 24px; min-height: 0; }
/* The colony stands on the ice itself here: no ground of its own; putting a project away is the console's to do. */
.home__colony { background: none; border-radius: 0; }
.home__colony :deep(:is(.cc-env, .cc-gate)) { display: none; }
.home__colony :deep(.cc-tag--ask .cc-tag__note) { color: var(--nk-warn); }
.home__colony :deep(.cc-tag__main) { background: var(--nk-surface-solid); box-shadow: 0 0 0 .75px var(--nk-card-edge); }
.home__tag { position: absolute; right: 18px; bottom: 26px; scale: 1.55; }
.home__tag.nk-ktag--mark { --nk-ktag-size: 28px; --nk-ktag-mark: 21px; scale: none; }
.home__her { grid-column: 2; align-self: end; justify-self: end; --nk-guide-pet: 208px; --nk-guide-w: 300px; --nk-guide-font: var(--nk-fs-md); }
.home__failed { grid-column: 1 / -1; margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.home__lately { display: flex; align-items: baseline; gap: 10px; min-height: 24px; margin: 8px 0 0; overflow: hidden; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.home__lately small { flex: none; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.home__lately span { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.home--low .home__stage { grid-template-columns: minmax(0, 1fr); }
.home--low .home__her { grid-column: 1; align-self: end; justify-self: stretch; z-index: 4; }
@media (max-width: 1100px) {
  .home { padding-inline: 24px; }
  .home__stage { grid-template-columns: minmax(0, 1fr) 232px; column-gap: 12px; }
  .home__her { --nk-guide-pet: 168px; --nk-guide-w: 232px; --nk-guide-font: var(--nk-fs-sm); }
}
</style>
