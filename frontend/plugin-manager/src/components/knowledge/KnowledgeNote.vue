<template>
  <!-- Something to know before going on: a small dot and a sentence or two, not a colored box. -->
  <p class="knowledge-note" role="note">
    <i class="knowledge-note__dot" aria-hidden="true" />
    <span><slot /></span>
  </p>
</template>

<style scoped>
.knowledge-note { display: flex; align-items: flex-start; gap: 10px; margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.knowledge-note__dot { flex: none; width: 8px; height: 8px; margin-top: .45em; border-radius: 50%; background: var(--nk-dot-warn); box-shadow: 0 0 0 3px color-mix(in srgb, var(--nk-dot-warn) 22%, transparent); }
</style>
