<template><span><template v-for="(piece, at) in piecesOf(text)" :key="at"><strong v-if="at % 2" class="said__strong">{{ piece }}</strong><template v-else>{{ piece }}</template></template></span></template>

<script setup lang="ts">
import { piecesOf } from '../strong'

/** A sentence in which names and numbers may stand out (`strong`). */
defineProps<{ text: string }>()
</script>

<style scoped>
.said__strong { color: inherit; font: inherit; font-weight: 600; letter-spacing: inherit; }
</style>
