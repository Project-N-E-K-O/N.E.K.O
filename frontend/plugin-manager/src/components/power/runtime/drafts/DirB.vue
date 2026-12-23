<template>
  <div class="b">
    <nav class="b__list" data-part="list">
      <template v-for="group in groups" :key="group.title">
        <h2 v-if="group.rows.length"><span>{{ group.title }}</span><b>{{ group.rows.length }}</b></h2>
        <button v-for="row in group.rows" :key="row.name" type="button" class="b__row" :aria-current="row.name === shown ? 'true' : undefined" @click="shown = row.name">
          <KindHead :kind="row.name" :state="stateOf(row)" class="b__head" />
          <span class="b__text"><strong>{{ nameOf(row) }}</strong><small :class="{ 'is-warn': toneOf(stateOf(row)) === 'warn' }">{{ stateWords(row, false) }}</small></span>
          <i v-if="row.name === at" class="nk-star b__star" title="新活先交给它" />
        </button>
      </template>
    </nav>
    <section v-if="cur" class="nk-card b__card" data-part="card">
      <KindFigure :kind="cur.name" :state="stateOf(cur)" class="b__figure" />
      <div class="b__intro">
        <h3>{{ nameOf(cur) }}</h3>
        <StateWord :row="cur" />
        <ul>
          <li v-for="one in able" :key="one.words" :class="{ 'is-heed': one.heed }"><NekoIcon :icon="one.icon" :size="15" /><span>{{ one.words }}</span></li>
        </ul>
        <el-button v-if="go" type="primary" round>{{ go }}</el-button>
        <span v-else class="b__now"><i class="nk-star" />新活先交给它</span>
      </div>
      <dl class="b__facts">
        <div v-if="cur.version"><dt>版本</dt><dd>{{ cur.version }}</dd></div>
        <div v-if="cur.installation?.path"><dt>装在</dt><dd class="is-code">{{ cur.installation?.path }}</dd></div>
        <div v-if="cur.sessions"><dt>在用它的</dt><dd>{{ cur.sessions }} 只使魔</dd></div>
        <div v-if="cur.installation?.install_help && !go.startsWith('看')"><dt>安装说明</dt><dd><a href="#">官方那一页<NekoIcon :icon="iconExternal" :size="14" /></a></dd></div>
      </dl>
      <div v-if="!isOurs(cur)" class="b__limits"><h4>什么时候停下来问你<small>所有外部程序共用</small></h4><Limits /></div>
    </section>
  </div>
</template>
<script setup lang="ts">
import { computed, ref } from 'vue'
import { iconExternal } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import KindHead from '@/agency/components/KindHead.vue'
import KindFigure from '@/agency/components/KindFigure.vue'
import { abilitiesOf, stateOf, toneOf } from '@/agency/summon/kindRow'
import { useWords } from '@/agency/words'
import Limits from './Limits.vue'
import StateWord from './StateWord.vue'
import { isOurs, nameOf, query, stateWords, useKinds } from './draft'
const words = useWords()
const { rows, at } = useKinds()
const shown = ref(query.get('kind') ?? 'codex')
const cur = computed(() => rows.value.find((row) => row.name === shown.value))
const go = computed(() => {
  if (!cur.value || cur.value.name === at.value) return ''
  return { old: '看怎么更新', node: '看怎么更新', unread: '再看一眼', away: '看安装说明', signin: '去登录', broken: '再试一次' }[stateOf(cur.value) as string] ?? '新活先交给它'
})
const able = computed(() => (cur.value ? abilitiesOf(cur.value.capabilities, words) : []))
const groups = computed(() => [
  { title: '我们带的', rows: rows.value.filter(isOurs) },
  { title: '外部程序', rows: rows.value.filter((row) => !isOurs(row) && stateOf(row) !== 'away') },
  { title: '还没装的', rows: rows.value.filter((row) => !isOurs(row) && stateOf(row) === 'away') },
])
</script>
<style scoped>
.b { display: grid; grid-template-columns: 292px minmax(0, 1fr); column-gap: 32px; align-items: start; }
.b__list { display: grid; row-gap: 2px; }
.b__list h2 { display: flex; align-items: baseline; gap: 8px; margin: 14px 0 4px; padding: 0 12px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.b__list h2:first-child { margin-top: 0; }
.b__list h2 b { color: var(--nk-ink-3); font: var(--nk-type-value); letter-spacing: 0; }
.b__row { display: grid; grid-template-columns: 40px minmax(0, 1fr) auto; align-items: center; column-gap: 16px; height: 58px; padding: 0 14px 0 12px; border: 0; border-radius: var(--nk-r-ctl); background: none; cursor: pointer; text-align: start; }
.b__row:hover { background: color-mix(in srgb, var(--nk-card) 60%, transparent); }
.b__row[aria-current="true"] { background: color-mix(in srgb, var(--nk-primary) 8%, var(--nk-card)); box-shadow: 0 0 0 1px color-mix(in srgb, var(--nk-primary) 75%, transparent), 0 0 0 4px color-mix(in srgb, var(--nk-primary) 14%, transparent); }
.b__text { display: grid; gap: 2px; min-width: 0; }
.b__text strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: calc(var(--nk-ls) * .04em); }
.b__text small { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.b__text small.is-warn { color: var(--nk-warn); }
.b__star { width: 15px; height: 15px; color: var(--nk-primary); }
.b__card { display: grid; grid-template-columns: 300px minmax(0, 1fr); column-gap: 28px; padding: 40px 36px 32px 28px; border-radius: var(--nk-r-panel); }
.b__figure { margin-top: 44px; }
.b__intro h3 { margin: 0 0 8px; color: var(--nk-ink); font: var(--nk-fw-title) var(--nk-fs-2xl)/1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .06em); }
.b__intro ul { display: grid; row-gap: 8px; margin: 18px 0 22px; padding: 0; list-style: none; }
.b__intro li { display: flex; align-items: center; gap: 10px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.b__intro li.is-heed { color: var(--nk-warn); }
.b__now { display: inline-flex; align-items: center; gap: 10px; color: var(--nk-primary-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.b__facts { grid-column: 1 / -1; display: grid; row-gap: 10px; margin: 30px 8px 0; padding-top: 22px; border-top: 1px solid var(--nk-line); }
.b__facts > div { display: grid; grid-template-columns: 96px minmax(0, 1fr); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.b__facts dt { color: var(--nk-ink-2); }
.b__facts dd { margin: 0; color: var(--nk-ink); overflow-wrap: anywhere; }
.b__facts dd.is-code { font-family: var(--nk-font-mono); letter-spacing: 0; font-size: 12.5px; }
.b__facts a { display: inline-flex; align-items: center; gap: 6px; color: var(--nk-primary-ink); text-decoration: none; }
.b__limits { grid-column: 1 / -1; margin: 26px 8px 0; }
.b__limits h4 { display: flex; align-items: baseline; gap: 12px; margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.b__limits h4 small { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.b__limits .nk-card { padding: 0; background: none; box-shadow: none; border: 0; }
</style>
