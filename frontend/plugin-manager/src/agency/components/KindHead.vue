<template>
  <!-- A kind's own head, at whatever size the page gives it (`--nk-fam-size`): the plain familiar, how it stands told by its pose. -->
  <span class="nk-fam khead" :class="{ 'khead--away': state === 'away' }" aria-hidden="true">
    <span class="nk-fam__plate"><img :src="picture" alt="" draggable="false" decoding="async"></span>
    <KindTag :kind="kind" />
    <span v-if="mark" class="nk-fam__mark" :class="{ 'nk-fam__mark--bad': mark === 'bad' }"><NekoIcon :icon="mark === 'lock' ? iconLock : iconExclaim" class="nk-icon--bold" /></span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { iconExclaim, iconLock } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import KindTag from './KindTag.vue'
import { spriteOf } from '../sprites'
import { markFor, poseFor } from '../summon/kindRow'
import type { KindState } from '../summon/kindRow'

const props = defineProps<{ kind: string; state: KindState }>()
const picture = computed(() => spriteOf('', 'general', poseFor(props.state)))
const mark = computed(() => markFor(props.state))
</script>

<style scoped>
.khead--away > .nk-fam__plate { opacity: .62; }
/* Within the head: on a row it would else come too near the line above. */
.khead > .nk-fam__mark { left: 0; top: 0; }
</style>
