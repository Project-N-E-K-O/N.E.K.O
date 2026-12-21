<template>
  <span v-if="kind_.tag" class="nk-ktag" :class="tagClass(kind)">{{ kind_.tag }}</span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { kindOf, tagClass } from '../kinds'

/** The two letters of a kind of familiar. The ones of the house wear none. */
const props = defineProps<{ kind: string }>()
const kind_ = computed(() => kindOf(props.kind))
</script>
