<template>
  <span v-if="mark" class="nk-ktag nk-ktag--mark"><img :src="mark" alt="" draggable="false" decoding="async"></span>
  <span v-else-if="kind_.tag" class="nk-ktag" :class="tagClass(kind)">{{ kind_.tag }}</span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { kindOf, tagClass } from '../kinds'
import { markOf } from '../marks'

/** Whose program a familiar is: its maker's mark, or two letters for one whose mark we do not have. The ones of the house wear none. */
const props = defineProps<{ kind: string }>()
const kind_ = computed(() => kindOf(props.kind))
const mark = computed(() => markOf(props.kind))
</script>
