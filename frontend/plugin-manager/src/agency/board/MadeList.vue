<template>
  <ul class="made" :class="{ 'made--small': small }">
    <li v-for="item in made" :key="item.id" :class="{ 'has-picture': isPicture(item.mime) && !unseen.has(item.id) }">
      <a v-if="isPicture(item.mime) && !unseen.has(item.id)" class="made__picture" :href="urlOf(item.id)" target="_blank" rel="noopener noreferrer" :title="item.name" @click="handleExternalLinkClick($event, urlOf(item.id))"><img :src="urlOf(item.id)" :alt="item.name" loading="lazy" @error="unseen.add(item.id)"></a>
      <span class="made__line"><NekoIcon :icon="iconGift" class="made__icon" /><span class="made__name" @pointerenter="titleWhenCut">{{ item.name }}</span><span class="made__size">{{ formatBytes(item.bytes) }}</span></span>
    </li>
  </ul>
</template>

<script setup lang="ts">
import { reactive } from 'vue'
import { iconGift } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { getCommissionArtifactContentUrl } from '@/api/console'
import { formatBytes } from '@/components/power/powerFormat'
import { titleWhenCut } from '@/utils/cutTitle'
import { handleExternalLinkClick } from '@/utils/openExternal'
import type { Artifact } from '../journal/types'

/** What it handed over: a picture as itself, anything else by its name. */
const props = withDefaults(defineProps<{ commission: string; made: readonly Artifact[]; small?: boolean }>(), { small: false })
/** Pictures that cannot be fetched any more: a line like any other file. */
const unseen = reactive(new Set<string>())
const urlOf = (id: string) => getCommissionArtifactContentUrl(props.commission, id)
/** What the host gives out of what was handed over: these four, and nothing else. */
const PICTURES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
const isPicture = (mime: string) => PICTURES.has(mime.split(';', 1)[0]!.trim().toLowerCase())
</script>

<style scoped>
.made { display: grid; row-gap: 20px; margin: 0; padding: 0; list-style: none; }
.made--small { row-gap: 8px; }
.made li { display: grid; row-gap: 8px; min-width: 0; }
.made__line { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 22px; }
.made__icon { width: 14px; height: 14px; color: var(--nk-ink-3); }
.made__name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: 400 12.5px/1.5 var(--nk-font-mono); letter-spacing: 0; }
.made__size { flex: none; color: var(--nk-ink-3); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; }
.made__picture img { display: block; max-width: 100%; max-height: 420px; border-radius: var(--nk-r-ctl); box-shadow: 0 0 0 .75px var(--nk-card-edge); }
/* In the overview: a small picture at the beginning of its line. */
.made--small li.has-picture { grid-template-columns: 54px minmax(0, 1fr); align-items: center; column-gap: 12px; }
.made--small .has-picture .made__icon { display: none; }
.made--small .made__picture img { width: 54px; height: 40px; border-radius: var(--nk-r-row); object-fit: cover; }
</style>
