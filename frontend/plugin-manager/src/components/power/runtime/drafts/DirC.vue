<template>
  <div class="c">
    <section class="nk-card c__now" data-part="now">
      <KindFigure v-if="now" :kind="now.name" :state="stateOf(now)" class="c__figure" />
      <div class="c__say">
        <small>新活先交给</small>
        <h2>{{ now ? nameOf(now) : '' }}</h2>
        <p>点别的卡片上的星，就换成那一种</p>
        <p>正在办的活不会换</p>
      </div>
      <div class="c__limits">
        <h3>外部程序办活，到了这里就停下来问你</h3>
        <div><b class="nk-num">4</b><span>小时</span><i /><b class="nk-num">60</b><span>条</span><el-button class="c__edit" text round><NekoIcon :icon="iconEdit" :size="16" /></el-button></div>
      </div>
    </section>
    <header class="c__head"><h2>装好的</h2><p>外部程序读文件不会先问你，改东西前才问</p></header>
    <div class="c__grid" data-part="grid">
      <article v-for="row in here" :key="row.name" class="nk-card c__card" :aria-current="row.name === at ? 'true' : undefined">
        <KindHead :kind="row.name" :state="stateOf(row)" class="c__cat" />
        <div class="c__text"><h3>{{ nameOf(row) }}</h3><p>{{ factOf(row) }}</p></div>
        <button type="button" class="c__star" :class="{ 'is-on': row.name === at }" :title="row.name === at ? '新活先交给它' : '让它先接新活'" :disabled="!canCome(stateOf(row))"><i class="nk-star" /></button>
        <footer><StateWord :row="row" /><NekoIcon :icon="iconChevRight" :size="16" class="c__go" /></footer>
      </article>
    </div>
    <template v-if="away.length">
      <header class="c__head"><h2>还没装的</h2><p>照官方的说明装好，再回来就能看见它</p></header>
      <div class="c__away" data-part="away">
        <button v-for="row in away" :key="row.name" type="button"><KindHead :kind="row.name" state="away" class="c__small" /><span>{{ nameOf(row) }}</span></button>
      </div>
    </template>
  </div>
</template>
<script setup lang="ts">
import { computed } from 'vue'
import { iconChevRight, iconEdit } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import KindHead from '@/agency/components/KindHead.vue'
import KindFigure from '@/agency/components/KindFigure.vue'
import { canCome, stateOf } from '@/agency/summon/kindRow'
import StateWord from './StateWord.vue'
import { factOf, nameOf, useKinds } from './draft'
const { rows, at } = useKinds()
const now = computed(() => rows.value.find((row) => row.name === at.value))
const here = computed(() => rows.value.filter((row) => stateOf(row) !== 'away'))
const away = computed(() => rows.value.filter((row) => stateOf(row) === 'away'))
</script>
<style scoped>
.c__now { display: grid; grid-template-columns: 300px minmax(0, 1fr) auto; align-items: center; column-gap: 32px; height: 232px; padding: 0 40px 0 24px; border-radius: var(--nk-r-panel); }
.c__figure { margin-top: 10px; }
.c__say small { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .14em); }
.c__say h2 { margin: 6px 0 14px; color: var(--nk-ink); font: var(--nk-fw-title) var(--nk-fs-2xl)/1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .16em); }
.c__say p { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.c__limits { padding-inline-start: 32px; border-inline-start: 1px solid var(--nk-line); }
.c__limits h3 { margin: 0 0 12px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.c__limits > div { display: flex; align-items: baseline; gap: 6px; }
.c__limits b { color: var(--nk-ink); font-size: var(--nk-fs-2xl); font-weight: 500; line-height: 1; }
.c__limits span { color: var(--nk-ink-2); font: var(--nk-type-hint); }
.c__limits i { width: 18px; }
.c__edit { align-self: center; margin-inline-start: auto; }
.c__head { display: flex; align-items: baseline; gap: 16px; margin: 32px 6px 14px; }
.c__head h2 { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.c__head p { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.c__grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 18px; }
.c__card { display: grid; grid-template-columns: 60px minmax(0, 1fr) 30px; column-gap: 16px; row-gap: 14px; align-items: center; padding: 20px 20px 16px 20px; }
.c__card[aria-current="true"] { box-shadow: 0 0 0 1.5px color-mix(in srgb, var(--nk-primary) 75%, transparent), 0 0 0 5px color-mix(in srgb, var(--nk-primary) 14%, transparent); }
.c__cat { --nk-fam-size: 60px; }
.c__text { min-width: 0; }
.c__text h3 { margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: 500 var(--nk-fs-lg)/1.35 var(--nk-font); letter-spacing: calc(var(--nk-ls) * .04em); }
.c__text p { margin: 4px 0 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.c__star { align-self: start; display: grid; place-items: center; width: 30px; height: 30px; padding: 0; border: 0; border-radius: 50%; background: none; color: var(--nk-ink-3); cursor: pointer; }
.c__star .nk-star { width: 17px; height: 17px; opacity: .45; }
.c__star.is-on { color: var(--nk-on-lit); background: var(--nk-lit); box-shadow: var(--nk-lit-glow); }
.c__star.is-on .nk-star { opacity: 1; }
.c__star:disabled { visibility: hidden; }
.c__card footer { grid-column: 1 / -1; display: flex; align-items: center; justify-content: space-between; padding-top: 12px; border-top: 1px solid var(--nk-line); }
.c__go { color: var(--nk-ink-3); }
.c__away { display: flex; flex-wrap: wrap; gap: 8px 12px; }
.c__away button { display: inline-flex; align-items: center; gap: 16px; height: 56px; padding: 0 20px 0 12px; border: 0; border-radius: var(--nk-r-ctl); background: color-mix(in srgb, var(--nk-card) 60%, transparent); box-shadow: 0 0 0 .75px var(--nk-card-edge); color: var(--nk-ink-2); font: var(--nk-type-row); letter-spacing: calc(var(--nk-ls) * .04em); cursor: pointer; }
.c__small { --nk-fam-size: 38px; }
</style>
