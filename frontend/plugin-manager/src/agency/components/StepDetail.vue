<template>
  <OutputBlock v-if="entry.type === 'thinking'" :text="entry.text" :full="entry.ended_at === null ? null : entry.full" plain />
  <ul v-else-if="entry.type === 'plan'" class="plan">
    <li v-for="(step, index) in entry.steps" :key="index" :class="`is-${step.status}`"><i class="nk-pawmark" :class="{ 'is-on': step.status === 'completed' }" /><span>{{ step.text }}</span></li>
  </ul>
  <p v-else-if="entry.type === 'ask'" class="note note--said">{{ entry.answer }}</p>
  <OutputBlock v-else-if="entry.type === 'notice'" :text="entry.detail ?? ''" wrap />
  <div v-else-if="entry.type === 'tool'" class="parts">
    <OutputBlock v-if="showsArgs" :text="entry.args" :full="entry.args_full" :lang="argsLang" wrap />
    <OutputBlock v-if="showsResult" :text="entry.result" :full="entry.ended_at === null ? null : entry.result_full" :lang="resultLang" :wrap="entry.tool_kind !== 'read'" />
    <div v-for="file in patches" :key="file.path">
      <p v-if="patches.length > 1" class="note path">{{ file.path }}</p>
      <DiffBlock :patch="file.patch!" />
    </div>
    <ul v-if="entry.links?.length" class="links">
      <li v-for="link in entry.links" :key="link.url"><a v-if="isLink(link.url)" :href="link.url" target="_blank" rel="noopener noreferrer" @click="handleExternalLinkClick($event, link.url)">{{ link.title || link.url }}</a><span v-else>{{ link.title || link.url }}</span><span class="note">{{ hostOf(link.url) }}</span></li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { handleExternalLinkClick } from '@/utils/openExternal'
import DiffBlock from './DiffBlock.vue'
import OutputBlock from './OutputBlock.vue'
import { isLink } from '../journal/prose'
import type { StepEntry } from '../journal/turns'

/** What a step shows once it is opened: a preview of what went in and what came out. */
const props = defineProps<{ entry: StepEntry }>()
const tool = computed(() => (props.entry.type === 'tool' ? props.entry : null))
const patches = computed(() => (tool.value?.files ?? []).filter((file) => file.patch))
/** An edit is its changes, a search of the web its links: they say what went in, and what came out where it went well. */
const saysItself = computed(() => {
  const kind = tool.value?.tool_kind
  return kind === 'edit' || kind === 'write' ? patches.value.length > 0 : kind === 'web' && Boolean(tool.value?.links?.length)
})
const showsResult = computed(() => Boolean(tool.value?.result.trim()) && !(saysItself.value && tool.value?.state === 'ok'))
/** The line above says it already of a path, a command that fits, the words looked for. */
const showsArgs = computed(() => {
  const entry = tool.value
  if (!entry?.args.trim() || saysItself.value) return false
  return entry.tool_kind === 'shell' ? entry.args.length > 60 || entry.args.includes('\n') : !['read', 'search'].includes(entry.tool_kind)
})
const argsLang = computed(() => (tool.value?.tool_kind === 'shell' ? 'bash' : tool.value?.args.trimStart().startsWith('{') ? 'json' : ''))
const resultLang = computed(() => (tool.value?.tool_kind === 'read' ? tool.value.subject : ''))
function hostOf(url: string) {
  try {
    return new URL(url).host
  } catch {
    return ''
  }
}
</script>

<style scoped>
.note { margin: 0; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
/* As the user wrote it. */
.note--said { white-space: pre-wrap; overflow-wrap: anywhere; }
.path { margin: 0 0 4px; font-family: var(--nk-font-mono); letter-spacing: 0; }
.parts { display: grid; gap: 8px; }
.links, .plan { display: grid; gap: 6px; margin: 0; padding: 0; list-style: none; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.links li { display: flex; align-items: baseline; gap: 10px; min-width: 0; }
.links a { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-primary-ink); }
.plan li { display: grid; grid-template-columns: 18px minmax(0, 1fr); align-items: center; column-gap: 10px; color: var(--nk-ink-2); }
.plan .nk-pawmark { width: 18px; height: 18px; }
.plan .is-in_progress { color: var(--nk-ink); }
</style>
