<template>
  <section class="found" :aria-label="t('rail.find.said')" :aria-busy="state === 'asking' || state === 'reading'" data-testid="found">
    <h2 class="found__head">{{ t('rail.find.said') }}</h2>
    <ul class="found__list">
      <li v-for="{ row, each } in shown" :key="each.session" class="found__one" :data-found="each.session">
        <button type="button" class="found__who" data-line @click="emit('open', each.session)">
          <FamiliarBadge :avatar="row.avatar" :preset="row.preset" :runtime="row.runtime" :pose="poseOf(row)" size="sm" />
          <span class="found__name">{{ row.name }}</span>
          <span class="found__time">{{ each.places[0]?.at ? agoWords(each.places[0].at, now, words) : '' }}</span>
        </button>
        <button v-for="place in each.places" :key="place.entry" type="button" class="found__place" data-line :data-place="place.entry" @click="emit('open', each.session, place)">
          <span v-if="place.from" class="found__from">{{ t(`rail.find.from.${place.from}`) }}</span><template v-for="(piece, at) in place.pieces" :key="at"><mark v-if="piece.found">{{ piece.text }}</mark><template v-else>{{ piece.text }}</template></template>
        </button>
        <button v-if="each.total > each.places.length" type="button" class="found__more" @click="emit('further', each.session)">{{ n('rail.find.morePlaces', each.total - each.places.length) }}</button>
      </li>
    </ul>
    <button v-if="next" type="button" class="found__more found__more--sessions" data-testid="found-more" @click="emit('more')">{{ t('rail.find.older') }}</button>
    <p v-if="failure" class="found__note" role="status">{{ describe(failure) }}</p>
    <p v-else-if="state === 'reading' || (state === 'asking' && !found.length)" class="found__note" role="status"><i class="nk-star" />{{ t('rail.find.reading') }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import FamiliarBadge from '../components/FamiliarBadge.vue'
import { agoWords } from '../format'
import type { FoundPlace, FoundSession, SessionRow } from '../journal/types'
import { sessionOf } from '../outside/store'
import type { OutsideRow } from '../outside/types'
import { useRefusals } from '../refusals'
import { useAgencyStore } from '../store'
import { useNow } from '../useNow'
import { useWords } from '../words'
import { poseOf } from './status'

/** Where the words that are looked for were said: session by session, the one where that was last first. */
const props = defineProps<{ found: FoundSession[]; next: number | null; state: string; failure: unknown }>()
const emit = defineEmits<{ open: [session: string, place?: FoundPlace]; further: [session: string]; more: [] }>()
const words = useWords()
const { t, n } = words
const store = useAgencyStore()
const now = useNow()
const describe = useRefusals()
const NOBODY = { id: '', runtime: 'builtin', title: '', project: '', workdir: '', updated_at: null } as OutsideRow
/** As it stands now, where the list on top has it; one that was put away sleeps. */
const drawn = (each: FoundSession): SessionRow => store.rowOf(each.session)
  ?? { ...sessionOf(each.theirs ?? NOBODY, t('outside.untitled')), ...each.who, state: each.who ? 'asleep' : 'idle' }
const shown = computed(() => props.found.map((each) => ({ each, row: drawn(each) })))
</script>

<style scoped>
.found { padding-top: 14px; }
.found__head { display: flex; align-items: center; height: 28px; margin: 0; padding: 0 12px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.found__list { margin: 0; padding: 0; list-style: none; }
.found__one { display: grid; padding: 6px 0 8px; }
.found__who, .found__place { width: 100%; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; transition: background var(--nk-t-fast) var(--nk-ease); }
:is(.found__who, .found__place):hover { background: color-mix(in srgb, var(--nk-card) 60%, transparent); }
.found__who { display: grid; grid-template-columns: 28px minmax(0, 1fr) auto; align-items: center; column-gap: 12px; height: 36px; padding: 0 12px 0 16px; }
.found__name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.found__time { color: var(--nk-ink-2); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; white-space: nowrap; }
/* Two lines of it: where the words are is in the first, whatever stands before them. */
.found__place {
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; padding: 0; margin: 0 0 0 48px; width: calc(100% - 48px);
  border-block: 5px solid transparent; border-inline: 8px solid transparent; background-clip: border-box;
  color: var(--nk-ink-2); font: var(--nk-type-note); line-height: 1.6; letter-spacing: var(--nk-type-note-track); overflow-wrap: anywhere;
}
.found__from { color: var(--nk-ink); }
.found__place mark { background: none; color: var(--nk-hover-ink); font-weight: 600; }
.found__more { justify-self: start; height: 28px; margin-left: 48px; padding: 0 8px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.found__more:hover { color: var(--nk-hover-ink); }
.found__more--sessions { margin-left: 4px; }
.found__note { display: flex; align-items: center; gap: 8px; margin: 8px 12px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.found__note .nk-star { flex: none; width: 10px; height: 10px; color: var(--nk-primary); }
@media (prefers-reduced-motion: reduce) { .found__who, .found__place { transition: none; } }
</style>
