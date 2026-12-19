<script setup lang="ts">
import { useData, withBase } from 'vitepress'
import yui from '../../../static/assets/ui/yui-lean.png'

const { frontmatter } = useData()
</script>

<template>
  <section v-if="frontmatter.cognition" class="cognition" :aria-label="frontmatter.cognition.more">
    <div class="window">
      <div class="portrait" aria-hidden="true">
        <img :src="yui" width="282" height="296" alt="" />
      </div>
      <div class="inscription">
        <p lang="en">
          <span><b>Talker</b> gives her a voice.</span>
          <span><b>Thinker</b> gives her judgment.</span>
          <span><b>Worker</b> gives her agency.</span>
          <span><b>Persona</b> gives her identity.</span>
          <span><b>Brainstem</b> brings them to life.</span>
        </p>
        <a :href="withBase(frontmatter.cognition.link)">
          {{ frontmatter.cognition.more }} <span aria-hidden="true">→</span>
        </a>
      </div>
    </div>
  </section>
</template>

<style scoped>
.cognition {
  width: calc(100% - 48px);
  max-width: 1152px;
  margin: 0 auto 48px;
}
.window {
  position: relative;
  isolation: isolate;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: clamp(40px, 7vw, 104px);
  border-radius: var(--nk-r-panel);
  background: linear-gradient(105deg, transparent 4%, var(--nk-surface) 74%), var(--nk-glass-sky);
  box-shadow: inset 0 0 0 1px var(--nk-rim), 0 12px 36px -18px var(--nk-shadow);
}
.window::before {
  content: '';
  position: absolute;
  z-index: -1;
  inset: 0;
  border-radius: inherit;
  background: var(--nk-refraction) center / cover;
  opacity: .58;
  mix-blend-mode: multiply;
  mask-image: linear-gradient(to right, black, transparent 88%);
}
.portrait {
  position: relative;
  width: min(25vw, 282px);
  margin-block: 8px;
}
.portrait img {
  position: relative;
  width: 100%;
  height: auto;
  filter: drop-shadow(0 6px 12px var(--nk-shadow));
}
.portrait::before, .portrait::after {
  content: '';
  position: absolute;
  z-index: -1;
  pointer-events: none;
}
.portrait::before {
  inset: 17% -23% 11%;
  border: 1px solid var(--nk-rim);
  border-radius: 50%;
  transform: rotate(-19deg);
}
.portrait::after {
  left: -14%;
  top: 43%;
  width: 24px;
  height: 24px;
  background: var(--nk-star);
  mask: var(--nk-star-mask) center / contain no-repeat;
  scale: var(--nk-star-scale);
}
.inscription { padding: 28px 0 20px; }
.inscription p {
  font: italic 400 clamp(22px, 2vw, 27px)/1.4 Georgia, 'Times New Roman', serif;
  letter-spacing: normal;
  color: var(--nk-ink);
}
p span { display: block; }
b {
  display: inline-block;
  width: 5.65em;
  text-align: right;
  font-style: normal;
  font-weight: 700;
  color: var(--nk-primary-ink);
}
p span:last-child { margin-top: .45em; }
a {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 14px;
  min-height: 36px;
  font-size: 15px;
  font-weight: 500;
  letter-spacing: var(--nk-track-wide);
  color: var(--nk-primary-ink);
}
a::before {
  content: '';
  flex: 1;
  height: 1px;
  background: linear-gradient(to left, currentColor, transparent);
  opacity: .36;
}
a:hover, a:focus-visible { text-decoration: underline; text-underline-offset: 4px; }
@media (min-width: 640px) { .cognition { width: calc(100% - 96px); } }
@media (min-width: 960px) { .cognition { width: calc(100% - 128px); } }
@media (min-width: 640px) and (max-width: 859px) {
  .window { gap: 32px; }
  .portrait { width: 26vw; }
  .portrait::before { inset-inline: -12%; }
  .inscription p { font-size: 19px; }
}
@media (max-width: 639px) {
  .window { flex-direction: column; gap: 0; border-radius: var(--nk-r-card); }
  .portrait { width: 114px; margin: 8px 0 0; }
  .inscription { padding: 12px 0; }
  .inscription p { font-size: clamp(15px, 4.65vw, 22px); line-height: 1.56; }
  a { font-size: 13px; margin-top: 8px; }
}
</style>
