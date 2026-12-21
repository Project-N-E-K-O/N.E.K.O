<template>
  <section v-loading="loading" class="reviews-pane nk-card">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <header class="reviews-pane__head">
      <p class="reviews-pane__hint">{{ t('power.space.reviews.hint') }}</p>
    </header>
    <el-empty v-if="!loading && !reviews.length" :description="t('power.space.reviews.empty')" />
    <ol v-else class="review-timeline">
      <li v-for="review in reviews" :key="review.commission_id" :data-review="review.commission_id" class="review-item">
        <div class="review-item__when">
          <span class="review-item__dot" aria-hidden="true" />
          <time class="review-item__time">{{ review.ended }}</time>
        </div>
        <div class="review-item__main">
          <div class="review-item__title">{{ review.title || review.commission_id }}</div>
          <div v-if="!project && review.project" class="review-item__project">{{ review.project }}</div>
        </div>
        <div class="review-item__act">
          <el-button size="small" type="primary" plain @click="open(review)">{{ t('power.space.reviews.open') }}</el-button>
          <el-button size="small" type="danger" @click="askRemove(review)">{{ t('power.space.reviews.remove') }}</el-button>
        </div>
      </li>
    </ol>

    <el-dialog v-model="reading" :title="shown?.title || shown?.commission_id" width="680px">
      <pre class="plain" data-testid="review-text">{{ text }}</pre>
    </el-dialog>

    <el-dialog v-model="removing" :title="t('power.space.reviews.removeTitle')" width="440px">
      <p class="dialog-target">{{ target?.title || target?.commission_id }}</p>
      <p class="muted">{{ t('power.space.reviews.removeText') }}</p>
      <template #footer>
        <el-button text @click="removing = false">{{ t('common.cancel') }}</el-button>
        <el-button type="danger" :loading="busy" data-testid="review-remove-confirm" @click="remove">{{ t('power.space.reviews.remove') }}</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { deleteReview, listReviews, readReview } from '@/api/console'
import type { SpaceReview } from '@/api/console'
import { describeConsoleError } from '../powerFormat'

const props = defineProps<{ project?: string | null; archiveYear?: string | null }>()
const { t, te } = useI18n()
const reviews = ref<SpaceReview[]>([])
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const reading = ref(false)
const removing = ref(false)
// The review that is read and the one that is to be removed are two: one that is read late
// must not become the one a confirmation that is open removes.
const shown = ref<SpaceReview | null>(null)
const target = ref<SpaceReview | null>(null)
const text = ref('')
let turn = 0
// Counts what was opened: of two reads under way, the one asked for last is shown.
let opened = 0

/** Read the list; `keep` leaves the message of what just failed where it is. */
async function load(keep = false) {
  const mine = ++turn
  loading.value = true
  try {
    const answer = await listReviews(props.project, props.archiveYear)
    if (mine !== turn) return
    reviews.value = answer.reviews
    if (!keep) error.value = ''
  } catch (failure) {
    if (mine === turn) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === turn) loading.value = false
  }
}

async function open(review: SpaceReview) {
  const mine = ++opened
  try {
    const content = (await readReview(review.commission_id)).review.content
    if (mine !== opened) return
    text.value = content
    shown.value = review
    error.value = ''
    reading.value = true
  } catch (failure) {
    if (mine !== opened) return
    error.value = describeConsoleError(failure, t, te)
    void load(true)
  }
}

function askRemove(review: SpaceReview) {
  target.value = review
  removing.value = true
}

async function remove() {
  if (!target.value) return
  busy.value = true
  let failed = false
  try {
    await deleteReview(target.value.commission_id)
    error.value = ''
  } catch (failure) {
    failed = true
    error.value = describeConsoleError(failure, t, te)
  } finally {
    busy.value = false
    removing.value = false
    await load(failed)
  }
}

watch(() => [props.project, props.archiveYear], () => void load(), { immediate: true })
</script>

<style scoped>
.reviews-pane {
  padding: var(--nk-s-5);
}

.reviews-pane__head {
  padding-bottom: var(--nk-s-4);
}

.reviews-pane__hint {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
}

/* ── Chronological retrospective timeline ── */
.review-timeline {
  list-style: none;
  margin: 0 calc(var(--nk-s-5) * -1);
  padding: 0;
  border-top: 1px solid var(--nk-line);
}

.review-item {
  display: grid;
  grid-template-columns: 148px minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--nk-s-3) var(--nk-s-4);
  padding: var(--nk-s-4) var(--nk-s-5);
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.review-item + .review-item {
  border-top: 1px dashed var(--nk-line);
}

.review-item:hover {
  background: var(--nk-primary-soft);
}

.review-item__when {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  min-width: 0;
}

.review-item__dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--nk-primary);
}

.review-item__time {
  color: var(--nk-ink-3);
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  white-space: nowrap;
}

.review-item__main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.review-item__title {
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.review-item__project {
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.review-item__act {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-shrink: 0;
}

.review-item__act .el-button + .el-button {
  margin-left: 0;
}

.dialog-target {
  margin: 0 0 var(--nk-s-2);
  font: var(--nk-type-row);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.muted {
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
  margin: 0;
}

.plain {
  margin: 0;
  padding: var(--nk-s-4);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: var(--nk-font);
  font-size: var(--nk-fs-sm);
  line-height: 1.7;
  color: var(--nk-ink);
  max-height: 60vh;
  overflow: auto;
}

.block {
  margin-bottom: var(--nk-s-3);
}

@media (max-width: 768px) {
  .reviews-pane {
    padding: var(--nk-s-4);
  }

  .review-timeline {
    margin: 0 calc(var(--nk-s-4) * -1);
  }

  .review-item {
    grid-template-columns: minmax(0, 1fr);
    gap: var(--nk-s-2);
    padding: var(--nk-s-3) var(--nk-s-4);
  }

  .review-item__act {
    justify-content: flex-end;
  }
}

@media (prefers-reduced-motion: reduce) {
  .review-item {
    transition: none;
  }
}
</style>
