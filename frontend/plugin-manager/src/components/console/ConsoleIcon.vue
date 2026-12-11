<template>
  <svg class="console-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">
    <path v-for="d in ICONS[name]" :key="d" :d="d" />
  </svg>
</template>

<script lang="ts">
/**
 * Line icons for the console's own pieces, drawn as paths in the library's style
 * (static/avatar/avatar-ui-icons.js: 24 grid, round caps). Inline on purpose: an icon from
 * `@element-plus/icons-vue` lands in a chunk the first screen loads too.
 */
export const ICONS = {
  more: ['M4.75 12a1.25 1.25 0 1 0 2.5 0 1.25 1.25 0 1 0-2.5 0M10.75 12a1.25 1.25 0 1 0 2.5 0 1.25 1.25 0 1 0-2.5 0M16.75 12a1.25 1.25 0 1 0 2.5 0 1.25 1.25 0 1 0-2.5 0'],
  search: ['M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13ZM15.5 15.5 20 20'],
  refresh: ['M19.5 12a7.5 7.5 0 1 1-2.2-5.3M19.5 4.5v4h-4'],
  reloadAll: ['M19.5 12a7.5 7.5 0 1 1-2.2-5.3M19.5 4.5v4h-4', 'M12.6 8.5 10.4 12h3l-1.8 3.5'],
  import: ['M4 7.5A2.5 2.5 0 0 1 6.5 5h3l2 2h6A2.5 2.5 0 0 1 20 9.5v7a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 16.5v-9Z', 'M12 10.5v5M9.5 13h5'],
  update: ['M12 19V6.5M6.5 11 12 5.5l5.5 5.5'],
  box: ['M4.5 8 12 4l7.5 4v8L12 20l-7.5-4V8Z', 'M4.5 8 12 12l7.5-4M12 12v8'],
  globe: ['M12 20.5a8.5 8.5 0 1 0 0-17 8.5 8.5 0 0 0 0 17Z', 'M3.5 12h17M12 3.5c2.3 2.4 3.5 5.2 3.5 8.5s-1.2 6.1-3.5 8.5c-2.3-2.4-3.5-5.2-3.5-8.5S9.7 5.9 12 3.5Z'],
  external: ['M10.5 5H6.5A2.5 2.5 0 0 0 4 7.5v10A2.5 2.5 0 0 0 6.5 20h10a2.5 2.5 0 0 0 2.5-2.5v-4', 'M14 4h6v6M20 4l-8.5 8.5'],
  check: ['M5 12.5 10 17.5 19 7'],
  chevronLeft: ['M14.5 6 8.5 12l6 6'],
  chevronRight: ['M9.5 6l6 6-6 6'],
  chevronDown: ['M6 9.5l6 6 6-6'],
  user: ['M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM4.5 20c.9-3.5 3.8-5.5 7.5-5.5s6.6 2 7.5 5.5'],
  close: ['M6 6l12 12M18 6 6 18'],
  trash: ['M5 7h14M10 4.5h4M7 7l.8 11.2A2 2 0 0 0 9.8 20h4.4a2 2 0 0 0 2-1.8L17 7M10.3 10.5v6M13.7 10.5v6'],
  play: ['M8 5.5v13l10.5-6.5L8 5.5Z'],
  stop: ['M7 7h10v10H7z'],
  detail: ['M6.5 4h7.5l4 4v10.5A1.5 1.5 0 0 1 16.5 20h-10A1.5 1.5 0 0 1 5 18.5v-13A1.5 1.5 0 0 1 6.5 4Z', 'M8.5 12h7M8.5 15.5h5'],
  sliders: ['M5 7h8M17 7h2M5 17h2M11 17h8M15 4.5v5M9 14.5v5'],
  logs: ['M5 6.5h14M5 12h14M5 17.5h9'],
  panel: ['M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v11a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 17.5v-11Z', 'M4 9h16M9 9v11'],
  guide: ['M5 5.5A1.5 1.5 0 0 1 6.5 4H18v13H6.5A1.5 1.5 0 0 0 5 18.5v-13Z', 'M5 18.5A1.5 1.5 0 0 0 6.5 20H18v-3', 'M9 8h5'],
  build: ['M14.5 5.5 18.5 9.5M13 7l4 4-8.5 8.5H4.5v-4L13 7Z'],
  action: ['M13 3.5 5.5 13.5H12l-1 7 7.5-10H12l1-7Z'],
  filter: ['M4.5 6h15M7.5 12h9M10.5 18h3'],
  power: ['M12 4v8', 'M7.2 6.8a7.5 7.5 0 1 0 9.6 0'],
  export: ['M12 4v10.5M7.5 8.5 12 4l4.5 4.5', 'M4.5 14v3A2.5 2.5 0 0 0 7 19.5h10a2.5 2.5 0 0 0 2.5-2.5v-3'],
  expand: ['M14 4.5h5.5V10M10 19.5H4.5V14M19.5 4.5 13.5 10.5M4.5 19.5l6-6'],
} as const

export type ConsoleIconName = keyof typeof ICONS
</script>

<script setup lang="ts">
defineProps<{ name: ConsoleIconName }>()
</script>

<style scoped>
.console-icon {
  display: block; flex: none; width: 1em; height: 1em;
  stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round;
}
</style>
