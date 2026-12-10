<template>
  <!-- The library's line icons (static/avatar/avatar-ui-icons.js), drawn here: the console does not load that script. -->
  <svg class="nav-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <path v-for="d in PATHS[name]" :key="d" :d="d" />
    <circle v-if="name === 'gear'" cx="12" cy="12" r="3" />
  </svg>
</template>

<script setup lang="ts">
defineProps<{ name: keyof typeof PATHS }>()
</script>

<script lang="ts">
// Copied from the library, path for path: change them there first.
export const PATHS = {
  cat: ['M5 11V4.5l4.2 3h5.6l4.2-3V11a7 7 0 0 1-14 0Z', 'M9.5 11.5v.6M14.5 11.5v.6M11 14.5l1 .8 1-.8'],
  puzzle: ['M5.5 8H9.2a2.1 2.1 0 1 1 3.6 0h3.7v3.7a2.1 2.1 0 1 1 0 3.6v4.2h-11Z'],
  book: [
    'M5 4.5A1.5 1.5 0 0 1 6.5 3H19v15H6.5A1.5 1.5 0 0 0 5 19.5v-15ZM5 19.5A1.5 1.5 0 0 0 6.5 21H19',
    'M12 7.5c.3 1.6 1.2 2.5 2.8 2.8-1.6.3-2.5 1.2-2.8 2.8-.3-1.6-1.2-2.5-2.8-2.8 1.6-.3 2.5-1.2 2.8-2.8Z',
  ],
  gear: ['M12 3.3l1.7 2.1 2.7-.4.6 2.6 2.3 1.4-1.1 2.5 1.1 2.5-2.3 1.4-.6 2.6-2.7-.4L12 20.7l-1.7-2.1-2.7.4-.6-2.6-2.3-1.4 1.1-2.5-1.1-2.5 2.3-1.4.6-2.6 2.7.4L12 3.3Z'],
  flask: ['M9.5 3.5h5M10.5 3.5v6L5 18.5A1.5 1.5 0 0 0 6.3 20.7h11.4A1.5 1.5 0 0 0 19 18.5l-5.5-9v-6M8 14.5h8'],
} as const
</script>

<style scoped>
.nav-icon { width: 20px; height: 20px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
</style>
