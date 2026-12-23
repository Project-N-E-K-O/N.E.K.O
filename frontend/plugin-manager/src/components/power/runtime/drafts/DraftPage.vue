<template>
  <div class="page" :class="`page--${dir}`">
    <header class="page__head">
      <BackLink :to="{ path: '/dev' }" label="开发者中心" />
      <h1>使魔运行时</h1>
      <SectionTabs v-model="tab" class="page__tabs" :items="[{ id: 'runtime', label: '运行时' }, { id: 'plugins', label: 'DSH 插件' }]" label="使魔运行时" id-prefix="rt" />
    </header>
    <component :is="{ a: DirA, b: DirB, c: DirC }[dir]" />
  </div>
</template>
<script setup lang="ts">
import { ref } from 'vue'
import BackLink from '@/components/console/BackLink.vue'
import SectionTabs from '@/components/console/SectionTabs.vue'
import { query } from './draft'
import DirA from './DirA.vue'
import DirB from './DirB.vue'
import DirC from './DirC.vue'
const dir = (query.get('dir') ?? 'a') as 'a' | 'b' | 'c'
const tab = ref('runtime')
</script>
<style scoped>
.page { width: 100%; max-width: 1040px; margin: 0 auto; padding: 0 0 var(--nk-s-10); }
.page__head h1 { margin: 6px 0 14px; color: var(--nk-ink); font: var(--nk-fw-title) var(--nk-fs-2xl)/1.3 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .16em); }
.page__tabs { margin-bottom: 26px; }
</style>
