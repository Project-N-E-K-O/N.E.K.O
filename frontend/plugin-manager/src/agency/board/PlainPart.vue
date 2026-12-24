<template>
  <section class="plainpart">
    <component :is="open ? 'button' : 'div'" :type="open ? 'button' : undefined" class="plainpart__head" :class="{ 'is-open': open }" @click="open && emit('open')"><span class="plainpart__title">{{ title }}</span><span class="plainpart__side">{{ beside }}</span></component>
    <slot />
  </section>
</template>
<script setup lang="ts">
withDefaults(defineProps<{ title: string; beside?: string; open?: boolean }>(), { beside: '', open: false })
const emit = defineEmits<{ open: [] }>()
</script>
<style scoped>
.plainpart { padding: 4px 18px; --nk-ink: var(--nk-ink-2); --quiet-ok: color-mix(in oklab, var(--nk-ok) 60%, var(--nk-ink-2)); --quiet-danger: color-mix(in oklab, var(--nk-danger) 60%, var(--nk-ink-2)); }
.plainpart > :deep(p) { --nk-ok: var(--quiet-ok); --nk-danger: var(--quiet-danger); }
.plainpart__head { display: flex; align-items: baseline; gap: 12px; width: calc(100% + 20px); min-height: 28px; margin-inline: -10px; padding: 2px 10px; border: 0; border-radius: var(--nk-r-row); background: none; text-align: start; }
.plainpart__head.is-open { cursor: pointer; }
.plainpart__head.is-open:hover { background: var(--nk-primary-soft); }
.plainpart__title { flex: 1; color: var(--nk-ink-2); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.plainpart__side { color: var(--nk-ink-2); font: var(--nk-type-note); }
</style>
