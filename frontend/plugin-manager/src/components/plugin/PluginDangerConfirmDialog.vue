<template>
  <el-dialog
    :model-value="visible"
    width="420px"
    align-center
    append-to-body
    class="plugin-danger-dialog"
    :close-on-click-modal="!loading"
    :close-on-press-escape="!loading"
    @close="emit('close')"
  >
    <div class="danger-dialog">
      <section class="danger-dialog__hero">
        <span class="danger-dialog__badge">{{ actionLabel }}</span>
        <h3 class="danger-dialog__title">{{ title }}</h3>
        <p class="danger-dialog__message">{{ message }}</p>
      </section>

      <section class="danger-dialog__notice">
        <div class="danger-dialog__notice-title">{{ warningTitle }}</div>
        <p class="danger-dialog__notice-text">{{ hint }}</p>
      </section>

      <div class="danger-dialog__hold">
        <button
          type="button"
          class="danger-dialog__hold-button"
          :class="{
            'danger-dialog__hold-button--holding': isHolding,
            'danger-dialog__hold-button--loading': loading,
          }"
          :disabled="loading"
          @pointerdown.prevent="beginHold"
          @pointerup.prevent="cancelHold"
          @pointerleave="cancelHold"
          @pointercancel="cancelHold"
        >
          <span
            class="danger-dialog__hold-progress"
            :style="{ transform: `scaleX(${holdProgress})` }"
          />
          <span class="danger-dialog__hold-label">
            {{ loading ? loadingLabel : holdLabel }}
          </span>
        </button>
      </div>
    </div>

    <template #footer>
      <div class="danger-dialog__footer">
        <el-button text :disabled="loading" @click="emit('close')">
          {{ cancelLabel }}
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

const props = withDefaults(defineProps<{
  visible: boolean
  title: string
  message: string
  hint: string
  actionLabel: string
  warningTitle: string
  cancelLabel: string
  loadingLabel: string
  holdIdleLabel: string
  holdActiveLabel: string
  loading?: boolean
  holdMs?: number
}>(), {
  loading: false,
  holdMs: 1400,
})

const emit = defineEmits<{
  close: []
  confirm: []
}>()

const isHolding = ref(false)
const holdProgress = ref(0)

let holdStartTime = 0
let holdFrame: number | null = null
let confirmed = false

const holdLabel = computed(() => (isHolding.value ? props.holdActiveLabel : props.holdIdleLabel))

function resetHold() {
  isHolding.value = false
  holdProgress.value = 0
  holdStartTime = 0
  confirmed = false
  if (holdFrame !== null) {
    cancelAnimationFrame(holdFrame)
    holdFrame = null
  }
}

function tick() {
  const elapsed = performance.now() - holdStartTime
  const nextProgress = Math.min(elapsed / props.holdMs, 1)
  holdProgress.value = nextProgress

  if (nextProgress >= 1) {
    if (!confirmed) {
      confirmed = true
      emit('confirm')
    }
    isHolding.value = false
    holdFrame = null
    return
  }

  holdFrame = requestAnimationFrame(tick)
}

function beginHold() {
  if (props.loading || isHolding.value) {
    return
  }
  confirmed = false
  isHolding.value = true
  holdProgress.value = 0
  holdStartTime = performance.now()
  holdFrame = requestAnimationFrame(tick)
}

function cancelHold() {
  if (props.loading) {
    return
  }
  if (confirmed) {
    return
  }
  resetHold()
}

watch(
  () => props.visible,
  (visible) => {
    if (!visible) {
      resetHold()
    }
  },
)

watch(
  () => props.loading,
  (loading) => {
    if (loading) {
      isHolding.value = false
      if (holdFrame !== null) {
        cancelAnimationFrame(holdFrame)
        holdFrame = null
      }
      return
    }
    if (props.visible) {
      resetHold()
    }
  },
)

onBeforeUnmount(() => {
  resetHold()
})
</script>

<style scoped>
.danger-dialog {
  display: grid;
  gap: var(--nk-s-3);
}

.danger-dialog__hero,
.danger-dialog__notice {
  border-radius: var(--nk-r-ctl);
  padding: var(--nk-s-4) 18px;
}

.danger-dialog__hero {
  position: relative;
  overflow: hidden;
  background: var(--nk-card);
  border: 1px solid var(--nk-card-edge);
  box-shadow: var(--nk-card-shadow);
}
.danger-dialog__hero::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--nk-danger);
  pointer-events: none;
}

.danger-dialog__badge {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 0 10px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-danger-soft);
  color: var(--nk-danger);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
}

.danger-dialog__title {
  margin: 10px 0 6px;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-danger);
}

.danger-dialog__message,
.danger-dialog__notice-text {
  margin: 0;
  font-size: var(--nk-fs-sm);
  line-height: 1.6;
  color: var(--nk-ink-2);
}

.danger-dialog__notice {
  background: var(--nk-surface-sunken);
  border: 1px solid var(--nk-line);
}

.danger-dialog__notice-title {
  margin-bottom: 6px;
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: calc(var(--nk-ls, 1) * .06em);
  text-transform: uppercase;
  color: var(--nk-ink);
}

.danger-dialog__hold {
  padding-top: 2px;
}

.danger-dialog__hold-button {
  position: relative;
  overflow: hidden;
  width: 100%;
  min-height: 48px;
  border: none;
  border-radius: var(--nk-r-pill);
  background: var(--nk-danger-soft);
  color: var(--nk-danger);
  cursor: pointer;
  transition:
    transform var(--nk-t-fast) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease),
    background-color var(--nk-t-base) var(--nk-ease);
  touch-action: none;
}

.danger-dialog__hold-button:hover:not(:disabled) {
  background: var(--nk-danger-hover-bg);
  color: var(--nk-danger-hover-ink, var(--nk-danger));
  filter: var(--nk-danger-hover-filter, var(--nk-hover));
  box-shadow: var(--nk-hover-ring);
}

.danger-dialog__hold-button:active:not(:disabled),
.danger-dialog__hold-button--holding:not(:disabled) {
  background: var(--nk-danger-active-bg);
  color: var(--nk-danger-active-ink, var(--nk-danger));
  filter: var(--nk-danger-active-filter, var(--nk-hover));
}

.danger-dialog__hold-button--holding {
  transform: scale(var(--nk-press));
}

.danger-dialog__hold-button--loading,
.danger-dialog__hold-button:disabled {
  cursor: wait;
  opacity: 0.72;
}

.danger-dialog__hold-progress {
  position: absolute;
  inset: 0;
  transform-origin: left center;
  background: color-mix(in srgb, var(--nk-danger) 24%, transparent);
  transition: transform 0.08s linear;
}

.danger-dialog__hold-label {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  padding: 13px 18px;
  font-size: var(--nk-fs-md);
  font-weight: 500;
  letter-spacing: calc(var(--nk-ls, 1) * .06em);
}

.danger-dialog__footer {
  display: flex;
  justify-content: flex-end;
}

:global(.plugin-danger-dialog .el-dialog__body) {
  padding-top: 10px;
}

@media (prefers-reduced-motion: reduce) {
  .danger-dialog__hold-button,
  .danger-dialog__hold-progress {
    transition: none;
  }

  .danger-dialog__hold-button--holding {
    transform: none;
  }
}
</style>
