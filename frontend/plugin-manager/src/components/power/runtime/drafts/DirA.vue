<template>
  <div class="a">
    <div class="a__main">
      <section class="a__top" :class="top === 'card' ? 'nk-card a__top--card' : 'a__top--bare'" data-part="top">
        <KindFigure v-if="now" :kind="now.name" :state="stateOf(now)" class="a__cat" />
        <div class="a__who"><small>新活先交给</small><strong>{{ now ? nameOf(now) : '' }}</strong><StateWord v-if="now" :row="now" class="a__ok" /></div>
        <el-popover trigger="click" placement="bottom-end" :width="320" popper-class="a-pop">
          <template #reference><el-button class="a__swap" round>换一种</el-button></template>
          <div class="a__picks" role="radiogroup" aria-label="新活先交给">
            <button v-for="row in takers" :key="row.name" type="button" role="radio" :aria-checked="row.name === at" @click="at = row.name">
              <span class="a__star"><i class="nk-star" /></span><KindHead :kind="row.name" :state="stateOf(row)" class="nk-fam--lg" /><strong>{{ nameOf(row) }}</strong>
            </button>
          </div>
          <p class="a__note">正在办的活不会换</p>
        </el-popover>
      </section>

      <section class="a__group" data-part="outside">
        <header><h2>外部程序</h2><p>用的是你自己装、自己登录的那份。读文件不会先问你，改东西前才问</p></header>
        <div class="nk-card a__rows">
          <ListRow v-for="row in outsideHere" :key="row.name" clickable :title="nameOf(row)" :sub="factOf(row)">
            <template #lead><KindHead :kind="row.name" :state="stateOf(row)" class="a__head" /></template>
            <template #meta><StateWord :row="row" /></template>
            <template #trail><NekoIcon :icon="iconChevRight" :size="16" /></template>
          </ListRow>
          <ListRow v-if="away.length > 1" clickable class="a__away" @open="open = !open" :title="`还没装的 ${away.length} 种`" :sub="away.map(nameOf).join('、')">
            <template #lead><span class="a__pile"><KindHead v-for="row in away.slice(0, 3)" :key="row.name" :kind="row.name" state="away" class="nk-fam--sm" /></span></template>
            <template #meta><span /></template>
            <template #trail><NekoIcon :icon="open ? iconChevUp : iconChevDown" :size="16" /></template>
          </ListRow>
          <template v-if="open || away.length === 1">
            <ListRow v-for="row in away" :key="row.name" clickable :title="nameOf(row)" sub="照官方的说明装好，再回来就能看见它">
              <template #lead><KindHead :kind="row.name" state="away" class="a__head" /></template>
              <template #meta><StateWord :row="row" /></template>
              <template #trail><NekoIcon :icon="iconChevRight" :size="16" /></template>
            </ListRow>
          </template>
        </div>
      </section>

      <section class="a__group" data-part="ours">
        <header><h2>我们带的</h2><p>每一步都先问你</p></header>
        <div class="nk-card a__rows">
          <ListRow v-for="row in ours" :key="row.name" clickable :title="nameOf(row)" :sub="factOf(row)">
            <template #lead><KindHead :kind="row.name" :state="stateOf(row)" class="a__head" /></template>
            <template #meta><StateWord :row="row" /></template>
            <template #trail><NekoIcon :icon="iconChevRight" :size="16" /></template>
          </ListRow>
        </div>
      </section>

      <section class="a__group" data-part="limits">
        <header><h2>什么时候停下来问你</h2><p>只管外部程序</p></header>
        <Limits />
      </section>
    </div>
    <AgencyGuide class="a__her" say="拿不准就交给家里的，它什么都会一点" />
  </div>
</template>
<script setup lang="ts">
import { computed, ref } from 'vue'
import { iconChevDown, iconChevRight, iconChevUp } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ListRow from '@/components/console/ListRow.vue'
import AgencyGuide from '@/agency/components/AgencyGuide.vue'
import KindFigure from '@/agency/components/KindFigure.vue'
import KindHead from '@/agency/components/KindHead.vue'
import { canCome, stateOf } from '@/agency/summon/kindRow'
import Limits from './Limits.vue'
import StateWord from './StateWord.vue'
import { factOf, isOurs, nameOf, query, useKinds } from './draft'
const { rows, at } = useKinds()
const open = ref(false)
const top = query.get('top') ?? 'bare'
const takers = computed(() => rows.value.filter((row) => canCome(stateOf(row))))
const now = computed(() => rows.value.find((row) => row.name === at.value))
const ours = computed(() => rows.value.filter(isOurs))
const outsideHere = computed(() => rows.value.filter((row) => !isOurs(row) && stateOf(row) !== 'away'))
const away = computed(() => rows.value.filter((row) => !isOurs(row) && stateOf(row) === 'away'))
</script>
<style scoped>
.a { display: grid; grid-template-columns: minmax(0, 720px) minmax(0, 1fr); column-gap: 40px; align-items: start; }
.a__top { display: flex; align-items: center; gap: 28px; }
.a__cat { flex: none; }
.a__top--card { --fig: .84; height: 172px; padding: 0 32px 0 20px; border-radius: var(--nk-r-pill); }
.a__top--card .a__cat { margin-top: 6px; }
.a__top--bare { --fig: .92; height: 178px; padding-inline: 0 28px; }
.a__top--bare .a__cat { margin-inline-start: -8px; align-self: flex-end; }
.a__who { display: grid; grid-template-rows: 22px auto 22px; align-items: center; gap: 6px; }
.a__who small { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: calc(var(--nk-ls) * .14em); }
.a__who strong { color: var(--nk-ink); font: var(--nk-fw-title) var(--nk-fs-2xl)/1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .16em); }
.a__swap { margin-inline-start: auto; }
.a__group { margin-top: 30px; }
.a__group > header { display: flex; align-items: baseline; gap: 16px; margin: 0 6px 12px; }
.a__group h2 { flex: none; margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.a__group p { margin: 0; min-width: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.a__rows { padding: 6px 12px; }
.a__rows :deep(.list-row + .list-row) { position: relative; box-shadow: none; }
.a__rows :deep(.list-row + .list-row)::before { content: ""; position: absolute; inset: -.5px 14px auto; height: 1px; background: var(--nk-line); opacity: .7; }
.a__head { --nk-fam-size: 44px; margin-inline-end: 4px; }
.a__pile { display: flex; width: 48px; }
.a__pile .nk-fam + .nk-fam { margin-inline-start: -18px; }
.a__pile :deep(.nk-ktag) { display: none; }
.a__her { position: sticky; top: calc(100vh - 460px); justify-self: end; --nk-guide-pet: 208px; --nk-guide-w: 268px; --nk-guide-font: var(--nk-fs-md); }
</style>
<style>
.a-pop.el-popover.el-popper { padding: 10px; border: var(--nk-stroke) solid var(--nk-line-strong); border-radius: var(--nk-r-card); background: var(--nk-surface-solid); box-shadow: var(--nk-shadow-2); }
.a__picks { display: grid; row-gap: 2px; }
.a__picks button { display: grid; grid-template-columns: 20px 34px minmax(0, 1fr); align-items: center; column-gap: 14px; height: 50px; padding: 0 12px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; }
.a__picks button:hover { background: var(--nk-primary-soft); }
.a__picks strong { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: calc(var(--nk-ls) * .04em); }
.a__star { display: grid; place-items: center; width: 20px; height: 20px; border-radius: 50%; box-shadow: inset 0 0 0 1.5px var(--nk-line-strong); color: transparent; }
.a__star .nk-star { width: 11px; height: 11px; }
.a__picks [aria-checked="true"] .a__star { background: var(--nk-lit); box-shadow: var(--nk-lit-glow); color: var(--nk-on-lit); }
.a__note { margin: 8px 12px 6px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
