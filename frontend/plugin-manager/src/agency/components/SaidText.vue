<template><span><template v-for="(piece, at) in piecesOf(text)" :key="at"><strong v-if="piece.strong" class="said__strong">{{ piece.text }}</strong><template v-else>{{ piece.text }}</template></template></span></template>

<script setup lang="ts">
import { piecesOf } from '../strong'
import type { Said } from '../words'

/** A sentence in which names and numbers may stand out. */
defineProps<{ text: string | readonly Said[] }>()
</script>

<style scoped>
/* Bold, as the owner asked for in what she says: at 500 it cannot be told from the rest, and the font of her voice has one weight. */
.said__strong { color: inherit; font: inherit; font-weight: 600; letter-spacing: inherit; }
</style>
