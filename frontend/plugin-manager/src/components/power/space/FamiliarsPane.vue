<template>
  <section class="familiars-pane" data-testid="familiars-pane">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="familiars-error" />
    <!-- Of a project: one more familiar for it, and a leader where it has none. Not of the loose ones. -->
    <template v-if="project !== null && loaded && !error">
      <CrewTools :project="project" :has-leader="hasLeader" :lanlan-name="lanlanName" @changed="crewChanged" />
      <ProjectTrees :project="project" :refresh="board?.revision" @pr-delivered="refreshDeliveredPullRequest" />
      <!-- Whether the project gets a leader, asked before the thing that brought it up starts anywhere: at no familiar yet. -->
      <div v-if="leaderAsks.length" class="besides" data-testid="leader-asks">
        <BesideAsk
          v-for="item in leaderAsks" :key="item.id"
          :item="item" :profession="sourceProfession(item.beside, costumes)" :busy="besideBusyOf(item)" :error="besideFailedOf(item)" @answer="answerBeside(item, $event)"
        />
      </div>
    </template>
    <el-empty v-if="loaded && !members.length && !selectedId" :description="t('power.space.familiars.empty')" />

    <div v-if="members.length" class="members">
      <FamiliarCard
        v-for="card in members"
        :key="card.id"
        :card="card" :profession="originalProfession(card, costumes)"
        :class="{ chosen: card.id === selectedId, sub: !card.leader && hasLeader }"
        @open="emit('select', card.id)"
      />
    </div>

    <p v-if="members.length && !selected && !selectedId" class="pick-hint">{{ t('power.space.familiars.pick') }}</p>

    <!-- Those of it that take no work any more, to be recalled: under the ones that do. Shown
         with whatever board was read: something that was not taken (a sentence, a dismissal)
         is said above, and takes nothing off the page. -->
    <LibraryPane
      v-if="loaded && board" :project="project" :selected-id="selectedId" :refresh="`${board?.revision}:${libraryTurn}`"
      @select="emit('select', $event)" @recalled="crewChanged"
    />

    <!-- One the address names that is not on the board (not in use for days, its work long over):
         what was said in it and what it used are kept, and are read by its session all the same.
         (Here, and not in the agency: that has none of those another one started long ago, that were
         recalled into another session since, or that carry messages.)
         Said only of a board that was read, and that is the one the address means. -->
    <article v-if="offBoard" class="detail nk-card" :data-detail="selectedId" data-testid="familiar-past">
      <p class="muted">{{ t('power.space.familiars.notOnBoard') }}</p>
      <FamiliarPullRequest
        v-if="pullRequest || pullRequestReadFailed" :pull-request="pullRequest"
        :loading="readingPullRequest" :failed="pullRequestReadFailed" @refresh="loadPullRequest"
      />
      <div class="views" role="tablist">
        <button
          v-for="name in PAST_VIEWS"
          :key="name"
          type="button"
          role="tab"
          class="view"
          :class="{ on: pastView === name }"
          :aria-selected="pastView === name"
          :data-view="name"
          @click="pastView = name"
        >{{ t(`power.space.familiars.views.${name}`) }}</button>
      </div>
      <TranscriptPane v-if="pastView === 'talk'" :session-id="selectedId" />
      <ResumePane v-else-if="pastView === 'resume'" :session-id="selectedId" :refresh="libraryTurn" />
      <UsagePane v-else :session-id="selectedId" />
    </article>

    <article v-if="selected" class="detail nk-card" :data-detail="selected.id">
      <header class="detail__head">
        <div class="detail__identity">
          <h3><span class="nk-capbox">{{ selected.name }}</span></h3>
          <p class="detail__sub">{{ shownTitle }}<template v-if="selected.duty"> · {{ selected.duty }}</template></p>
        </div>
        <div class="tools">
          <el-button size="small" data-testid="card-edit" @click="edit">{{ t('power.space.familiars.editCard') }}</el-button>
          <!-- A member of a project with another one beside it: the other takes over all it did and had. -->
          <el-button v-if="mergeTargets.length" size="small" :disabled="busy !== ''" data-testid="familiar-merge" @click="askMerge">
            {{ t('power.space.familiars.merge') }}
          </el-button>
          <!-- A leader, or one that works in a project or on its own: not a copy or one another started. -->
          <el-button v-if="dismissable" size="small" :disabled="busy !== ''" data-testid="familiar-dismiss" @click="dismissing = true">
            {{ t('power.space.familiars.dismiss') }}
          </el-button>
        </div>
      </header>
      <!-- Out of use for long: it takes no work until it is recalled, from the library below. -->
      <p v-if="selected.shelved === 'idle'" class="shelved-note" data-testid="familiar-shelved">{{ t('power.space.familiars.shelvedIdle') }}</p>

      <dl class="facts">
        <div v-if="selected.runtime">
          <dt>{{ t('power.space.familiars.runtime') }}</dt>
          <dd>{{ selected.runtime === 'builtin' ? t('power.space.familiars.builtinRuntime') : selected.runtime }}</dd>
        </div>
        <div v-if="selected.model">
          <dt>{{ t('power.space.familiars.model') }}</dt>
          <dd class="fact-model">
            <span class="fact-mono">{{ selected.model }}</span>
            <!-- Set for this one by the user, whatever its kind. -->
            <span v-if="selected.model_set" class="set-by-user" data-testid="familiar-model-set">{{ t('power.space.familiars.modelSet') }}</span>
            <el-tooltip v-if="selected.model_fallback" :content="fallbackReason" placement="top">
              <span class="fell-back" tabindex="0" data-testid="familiar-fallback">{{ t('power.roles.fellBack') }}</span>
            </el-tooltip>
          </dd>
        </div>
        <div v-if="selected.context_tokens">
          <dt>{{ t('power.space.familiars.context') }}</dt>
          <dd class="fact-num">{{ selected.context_tokens.toLocaleString() }}</dd>
        </div>
        <!-- Made another kind since it last started work: it is that from its next start. -->
        <div v-if="selected.preset_was" data-testid="familiar-kind-pending">
          <dt>{{ t('power.home.preset') }}</dt>
          <dd>{{ t('power.space.familiars.presetPending', { now: kindName(selected.preset, selected.label), was: kindName(selected.preset_was) }) }}</dd>
        </div>
      </dl>

      <!-- It works in a git worktree of its own, or left what it changed there for the user. -->
      <TreeActions v-if="treeShown" :key="treeShown.id" :tree="treeShown" :title="selected.commission?.title" @changed="treeChanged" @delivering="onDelivering" />
      <p v-if="treeSaid.said && treeShown?.id !== treeSaid.tree" class="tree-said" role="status" data-testid="tree-said">
        {{ treeSaid.said }}<a v-if="treeSaid.prUrl && treeSaid.prUrl !== pullRequest?.url" :href="treeSaid.prUrl" target="_blank" rel="noopener noreferrer" class="pr-link" data-testid="tree-said-pr-link">{{ treeSaid.prUrl }}</a>
      </p>
      <FamiliarPullRequest
        v-if="pullRequest || pullRequestReadFailed" :pull-request="pullRequest"
        :loading="readingPullRequest" :failed="pullRequestReadFailed" @refresh="loadPullRequest"
      />

      <!-- Whether another is to do what waits for it, busy with something else: drawn under it, not there yet. -->
      <div v-if="besides.length" class="besides">
        <BesideAsk
          v-for="item in besides" :key="item.id"
          :item="item" :profession="sourceProfession(item.beside, costumes)" :busy="besideBusyOf(item)" :error="besideFailedOf(item)" @answer="answerBeside(item, $event)"
        />
      </div>

      <!-- What it asks is answered whichever view is open. -->
      <AskBox v-if="ask" :ask="ask" :busy="busy" :place="selected.commission?.id" @answer="answer" />
      <!-- Said here and not in a view: the question is gone once it is answered, whichever view is open. -->
      <p v-if="answered?.id === selected.id" class="status-note" role="status" data-testid="familiar-answer-note">{{ answered.said }}</p>

      <div class="views" role="tablist">
        <button
          v-for="name in views"
          :key="name"
          type="button"
          role="tab"
          class="view"
          :class="{ on: view === name }"
          :aria-selected="view === name"
          :data-view="name"
          @click="view = name"
        >{{ t(`power.space.familiars.views.${name}`) }}</button>
        <!-- What was said in it is in the agency's window: one place to talk to them all. -->
        <button v-if="isInAgency(selected)" type="button" class="nk-quietlink nk-quietlink--sm to-agency" data-testid="familiar-to-agency" @click="openAgency(selected.id)"><NekoIcon :icon="iconExternal" /><span>{{ t('power.space.familiars.toAgency') }}</span></button>
      </div>
      <TranscriptPane v-if="view === 'talk'" :session-id="selected.id" />
      <!-- Read again whenever the board says something of it changed (`resumeKey`). -->
      <ResumePane v-else-if="view === 'resume'" :session-id="selected.id" :refresh="resumeKey" />
      <UsagePane
        v-else-if="view === 'usage'" :session-id="selected.id"
        :refresh="`${selected.commission?.id}:${selected.state}:${selected.usage?.tokens ?? 0}:${selected.context_tokens ?? 0}`"
      />
      <div v-else class="doing-view">
        <section class="doing-block">
          <h4>{{ t('power.space.familiars.summary') }}</h4>
          <p class="text" data-testid="familiar-summary">{{ selected.summary || t('power.space.familiars.noSummary') }}</p>
        </section>

        <section class="doing-block doing-block--divided">
          <h4>{{ t('power.space.familiars.doing') }}</h4>
          <p v-if="!selected.commission" class="muted" data-testid="familiar-idle">{{ t('power.space.familiars.nothing') }}</p>
          <template v-else>
            <p class="text">
              <strong class="commission-title">{{ selected.commission.title }}</strong>
              <template v-if="selected.doing"><br>{{ selected.doing }}</template>
            </p>

            <div v-if="selected.state === 'working'" class="say">
              <el-input v-model="sentence" :placeholder="t('power.space.familiars.say')" data-testid="familiar-say" @keydown="enterKey.down" @keyup.enter="enterKey.up(tell)" />
              <div class="say__btns">
                <el-button type="primary" :loading="busy === 'tell'" :disabled="!sentence.trim() || busy !== ''" data-testid="familiar-send" @click="tell">
                  {{ t('power.space.familiars.send') }}
                </el-button>
                <el-tooltip :content="t('power.space.familiars.redirectHint')" placement="top">
                  <el-button :loading="busy === 'redirect'" :disabled="!sentence.trim() || busy !== ''" data-testid="familiar-redirect" @click="redirect">
                    {{ t('power.space.familiars.redirect') }}
                  </el-button>
                </el-tooltip>
                <el-tooltip :content="t('power.space.familiars.sideAskHint')" placement="top">
                  <el-button :loading="busy === 'ephemeral'" :disabled="!sentence.trim() || busy !== ''" data-testid="familiar-side-ask" @click="askSide">
                    {{ t('power.space.familiars.sideAsk') }}
                  </el-button>
                </el-tooltip>
              </div>
            </div>
            <div v-if="sideAnswer && sideAnswer.commissionId === selected.commission?.id" class="side-answer nk-accent-card" data-testid="familiar-side-answer">
              <div class="side-answer-head">
                <span class="side-answer-label">{{ t('power.space.familiars.sideAnswerLabel') }}</span>
                <button type="button" class="side-close" :aria-label="t('common.close')" @click="sideAnswer = null">
                  <NekoIcon :icon="iconX" class="side-close__icon" />
                </button>
              </div>
              <p class="text">{{ sideAnswer.text }}</p>
            </div>
            <div class="say say--foot">
              <span v-if="note" class="status-note" role="status" data-testid="familiar-note">{{ note }}</span>
              <span class="grow" />
              <el-button :disabled="busy !== ''" data-testid="familiar-stop" @click="stopping = true">
                {{ t('power.space.familiars.stop') }}
              </el-button>
            </div>
          </template>
        </section>
      </div>
    </article>

    <el-dialog v-model="editing" :title="t('power.space.familiars.editTitle', { name: selected?.name ?? '' })" width="560px">
      <p class="muted">{{ t('power.space.familiars.editHint') }}</p>
      <el-form label-position="top" @submit.prevent>
        <el-form-item v-if="renameable" :label="t('power.home.name')">
          <el-input v-model="draft.name" maxlength="60" data-testid="card-name" />
        </el-form-item>
        <el-form-item :label="t('power.home.title')"><el-input v-model="draft.title" maxlength="60" data-testid="card-title" /></el-form-item>
        <el-form-item :label="t('power.home.duty')"><el-input v-model="draft.duty" maxlength="200" data-testid="card-duty" /></el-form-item>
        <el-form-item :label="t('power.space.familiars.summary')">
          <el-input v-model="draft.summary" type="textarea" :autosize="{ minRows: 3, maxRows: 8 }" maxlength="600" data-testid="card-summary" />
        </el-form-item>
        <!-- What kind of familiar it is: for one that works in a project or on its own, not a leader, a copy or one another started. -->
        <el-form-item v-if="kindChanges" :label="t('power.home.preset')">
          <el-select v-model="draft.preset" data-testid="card-preset" popper-class="card-preset-options" :loading="!kindsRead" :disabled="!kindsRead">
            <el-option v-for="item in kinds" :key="item.name" :label="kindName(item.name, item.label)" :value="item.name" />
          </el-select>
          <p class="muted kind-hint">{{ t('power.space.familiars.presetHint') }}</p>
          <p v-if="kindWidens" class="kind-hint" data-testid="card-preset-widens">{{ t('power.space.familiars.presetWidens') }}</p>
          <p v-if="kindOnItsWord" class="kind-hint" data-testid="card-preset-on-word">{{ t('power.space.familiars.presetOnWord', { runtime: opened.runtime }) }}</p>
        </el-form-item>
        <!-- Which model this one is sent to, whatever its kind: a slot of the model panel, or as its kind has it. -->
        <el-form-item v-if="modelSettable" :label="t('power.space.familiars.model')">
          <el-select v-model="draft.model" data-testid="card-model" popper-class="card-model-options" :loading="!slotsRead" :disabled="!slotsRead">
            <el-option :label="t('power.space.familiars.modelByKind')" value="" />
            <el-option v-for="slot in slots" :key="slot.slot_id" :label="slotName(slot)" :value="slot.slot_id" />
          </el-select>
          <p class="muted kind-hint">{{ t('power.space.familiars.modelHint') }}</p>
          <p v-if="modelUnused" class="kind-hint" data-testid="card-model-unused">{{ t('power.space.familiars.modelUnused', { runtime: opened.runtime }) }}</p>
        </el-form-item>
      </el-form>
      <!-- Said here as well: the page behind the editor is covered by it. -->
      <el-alert v-if="cardError" :title="cardError" type="error" :closable="false" show-icon data-testid="card-error" />
      <template #footer>
        <el-button text @click="editing = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="busy === 'card'" data-testid="card-save" @click="saveCard">{{ t('power.space.familiars.save') }}</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="dismissing" :title="t('power.space.familiars.dismissTitle', { name: selected?.name ?? '' })" width="440px">
      <p class="muted">{{ t('power.space.familiars.dismissText') }}</p>
      <!-- Of a leader: who has the project's work from then on. -->
      <p v-if="selected?.kind === 'project'" class="muted" data-testid="dismiss-leader">{{ t('power.space.familiars.dismissLeaderText') }}</p>
      <!-- Said here as well: the page behind the dialog is covered by it. -->
      <el-alert v-if="dismissError" :title="dismissError" type="error" :closable="false" show-icon data-testid="dismiss-error" />
      <template #footer>
        <el-button text @click="dismissing = false">{{ t('common.cancel') }}</el-button>
        <el-button type="danger" :loading="busy === 'dismiss'" data-testid="familiar-dismiss-confirm" @click="dismiss">
          {{ t('power.space.familiars.dismiss') }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="merging" :title="t('power.space.familiars.mergeTitle', { name: selected?.name ?? '' })" width="480px">
      <p class="muted">{{ t('power.space.familiars.mergeText') }}</p>
      <el-form label-position="top" @submit.prevent>
        <el-form-item :label="t('power.space.familiars.mergeInto')">
          <el-select v-model="mergeInto" data-testid="merge-into" popper-class="merge-into-options">
            <el-option v-for="card in mergeTargets" :key="card.id" :label="card.name" :value="card.id" />
          </el-select>
        </el-form-item>
      </el-form>
      <el-alert v-if="mergeError" :title="mergeError" type="error" :closable="false" show-icon data-testid="merge-error" />
      <template #footer>
        <el-button text @click="merging = false">{{ t('common.cancel') }}</el-button>
        <el-button type="danger" :loading="busy === 'merge'" :disabled="!mergeInto" data-testid="familiar-merge-confirm" @click="merge">
          {{ t('power.space.familiars.merge') }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="stopping" :title="t('power.space.familiars.stopTitle')" width="440px">
      <p>{{ selected?.commission?.title }}</p>
      <p class="muted">{{ t('power.space.familiars.stopText') }}</p>
      <template #footer>
        <el-button text @click="stopping = false">{{ t('common.cancel') }}</el-button>
        <el-button :loading="busy === 'stop'" data-testid="familiar-stop-confirm" @click="stop">{{ t('power.space.familiars.stop') }}</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { iconExternal, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useI18n } from 'vue-i18n'
import {
  askEphemeralCommission, changeDuty, consoleErrorCode, dismissFamiliar, getFamiliarPullRequest, getProjectBoard, getRoleModels, getRuntimes, getTemplates,
  mergeFamiliar, redirectCommission, renameFamiliar, setFamiliarModel, stopCommission, tellCommission, writeCard,
} from '@/api/console'
import type { Board, BoardCard, BoardTree, FamiliarTemplate, RoleModelSlot, RuntimeListing, WorktreePullRequest } from '@/api/console'
import AskBox from '../AskBox.vue'
import { answeringAs, describeAnswerError, rememberAsks, saysSomething } from '../ask'
import type { GivenAnswer } from '../ask'
import { useBesideAnswers, useBesideAsks } from '../colony/useBesideAsks'
import BesideAsk from '../home/BesideAsk.vue'
import FamiliarCard from '../home/FamiliarCard.vue'
import { costumesOf, originalProfession, sourceProfession } from '../colony/figure/familiarIdentity'
import { describeConsoleError } from '../powerFormat'
import { sendAnswer } from '../useAskAnswers'
import CrewTools from './CrewTools.vue'
import FamiliarPullRequest from './FamiliarPullRequest.vue'
import LibraryPane from './LibraryPane.vue'
import ProjectTrees from './ProjectTrees.vue'
import ResumePane from './ResumePane.vue'
import TranscriptPane from './TranscriptPane.vue'
import TreeActions from './TreeActions.vue'
import UsagePane from './UsagePane.vue'
import { useEnterKey } from '@/utils/enterKey'
import { isInAgency, openAgency } from '@/utils/openAgency'

/** The familiars of a project, or with `project` null those that belong to none; and the one chosen, up close. */
const props = withDefaults(defineProps<{
  project: string | null
  selectedId: string
  /**
   * False while whoever shows this does not know yet which project the address means (`project`
   * is not that one then): nothing is concluded from a familiar being missing among those shown.
   * True when it is not said (a switch that is left out would read as false).
   */
  settled?: boolean
}>(), { settled: true })
const emit = defineEmits<{ select: [id: string] }>()
const { t, te } = useI18n()
const board = ref<Board | null>(null)
const loaded = ref(false)
const error = ref('')
// Why the card was not taken, for its editor alone: reading the board anew neither clears nor sets it.
const cardError = ref('')
const note = ref('')
rememberAsks()
// What is said of an answer that was taken while the sentence added to it was not, and of which
// familiar's: shown with that one only (the answer may come back after another was chosen).
const answered = ref<{ id: string; said: string } | null>(null)
// What came of the last thing done to its worktree: said after the worktree is gone from its card as well.
const treeSaid = ref({ tree: '', said: '', prUrl: '' })
const pullRequest = ref<WorktreePullRequest | null>(null)
const readingPullRequest = ref(false)
const pullRequestReadFailed = ref(false)
let pullRequestRead = 0
const busy = ref('')
const sentence = ref('')
const sideAnswer = ref<{ commissionId: string; text: string } | null>(null)
// Enter that picks a word of an input method is not Enter that sends.
const enterKey = useEnterKey()
// Which of the views of the chosen familiar is open: what it has in hand, what was said in it, what it used, what it has done so far.
const VIEWS = ['doing', 'talk', 'usage', 'resume'] as const
const view = ref<(typeof VIEWS)[number]>('doing')
// Of one that is not on the board there is no card to show what it is doing.
const PAST_VIEWS = ['talk', 'usage', 'resume'] as const
const pastView = ref<(typeof PAST_VIEWS)[number]>('talk')
const editing = ref(false)
const stopping = ref(false)
const dismissing = ref(false)
// Why it was not dismissed, for the dialog alone.
const dismissError = ref('')
// Counted up when a familiar was dismissed here: the library under the board is read again at once.
const libraryTurn = ref(0)
// Counted up whenever the editor is opened: what a save that was under way meanwhile finds out it is no longer the editor's by.
let editorTurn = 0
const draft = reactive({ name: '', title: '', duty: '', summary: '', preset: '', model: '' })
// The card as it was when the editor was opened, and whose it is.
const opened = reactive({ id: '', name: '', title: '', duty: '', summary: '', preset: '', kind: '', runtime: '', model: '' })
const renameable = computed(() => ['project', 'line', 'single', 'dialogue'].includes(opened.kind))
// The one chosen is merged into another member of its project.
const merging = ref(false)
const mergeInto = ref('')
// Why it was not merged, for the dialog alone.
const mergeError = ref('')
// What is to be said of the familiar that is chosen next: what came of a merge, said of the one that took the other over.
let carried = { id: '', said: '' }
// The slots of the model panel one familiar can be sent to, read when the editor is opened.
const slots = ref<RoleModelSlot[]>([])
const slotsRead = ref(false)
// A leader, a member, one that works on its own: not a copy or one another started, which go by whoever they are of.
const modelSettable = computed(() => ['project', 'line', 'single', 'dialogue'].includes(opened.kind))
// What each runtime can do, read when the editor is opened; null until then, and where it cannot be read.
const runtimes = ref<RuntimeListing[] | null>(null)
// Where the familiar was begun, and stays. One no longer known can do nothing the host asks for.
const begunIn = computed(() => {
  if (!opened.runtime || !runtimes.value) return null
  const can = runtimes.value.find(item => item.name === opened.runtime)?.capabilities
  return { ownModel: can?.per_session_model ?? false, ownTools: can?.native_tools ?? true }
})
// Begun in a runtime with one model for all its sessions, it is sent to that one, whatever is chosen here.
const modelUnused = computed(() => !!draft.model && begunIn.value?.ownModel === false)
// The kinds a familiar can be made, read when the editor is opened: the project's own templates among them.
const templates = ref<FamiliarTemplate[]>([])
const kindsRead = ref(false)
// Only one that works in a project or on its own is made another kind; a leader is no kind a member is made.
const kindChanges = computed(() => opened.kind === 'line' || opened.kind === 'single')
const kinds = computed(() => {
  const offered = templates.value.filter(item => item.valid && item.name !== 'boss' && item.name !== 'messenger')
  // The kind it is stays among them, also while the list is not read or its template cannot be used.
  if (opened.preset && !offered.some(item => item.name === opened.preset)) {
    offered.unshift({ name: opened.preset, label: '', description: '', avatar: 'general', source: '', valid: true, error: '' })
  }
  return offered
})
const kindOf = (name: string) => templates.value.find(item => item.name === name)
// To a kind that changes files, from one that is not known to: said before it is saved. (One whose
// template is gone or wrong is opened with nothing, and the host takes it for one that changes none.)
const kindWidens = computed(() =>
  draft.preset !== opened.preset && kindOf(draft.preset)?.changes_files === true && kindOf(opened.preset)?.changes_files !== true)
// Begun in a runtime with tools of its own, and to be a kind that withholds tools: it stays there, where the
// host cannot keep those tools from it, and is held to its kind by what it is told.
const kindOnItsWord = computed(() =>
  draft.preset !== opened.preset && begunIn.value?.ownTools === true && kindOf(draft.preset)?.needs_builtin === true)
// Asked for as often as the home panel asks: it answers "unchanged" quickly.
const POLL_MS = 2000
const POLL_FAILED_MS = 15000
// The library is read again when the board moves on, and now and then besides: one that is off
// the board is shelved by how long it was out of use alone, which changes nothing on the board.
const LIBRARY_EVERY_MS = 5 * 60_000
let libraryAt = Date.now()
let timer: ReturnType<typeof setTimeout> | null = null
let alive = true
let turn = 0

const members = computed<BoardCard[]>(() => {
  const now = board.value
  if (!now) return []
  if (props.project === null) {
    const channelCards = (now.channels ?? []).map(item => item.card).filter((c): c is BoardCard => Boolean(c?.id))
    return [...(now.loose ?? []), ...channelCards]
  }
  return (now.projects ?? []).find(project => project.name === props.project)?.members ?? []
})
const costumes = computed(() => costumesOf(board.value))
const hasLeader = computed(() => members.value.some(card => card.leader))
// Whose familiars they are: a new one of the project is that character's as well.
const lanlanName = computed(() => members.value.find(card => card.lanlan_name)?.lanlan_name ?? null)
const selected = computed(() => members.value.find(card => card.id === props.selectedId) ?? null)
// What the record of the chosen one is read again by: what it has in hand, what it used and when
// it was last in use (a commission that began and was over between two readings of the board
// leaves it with nothing in hand, as it was before), and the same of the copies of it shown
// under it. A commission of it carried on in a copy is its own, and changes the copy's card and
// not its. Not of the familiars it started, which are shown under it as well: what those do is
// no part of its record, and one at work would have it read over and over.
// Not by every change of the board: what another familiar does is nothing of this one's record.
const resumeKey = computed(() => {
  const card = selected.value
  if (!card) return ''
  const of = (item: BoardCard) =>
    `${item.id}:${item.commission?.id}:${item.state}:${item.usage?.tokens ?? 0}:${item.last_active_at ?? ''}`
  const copies = members.value.filter(item => item.kind === 'fork' && item.parent === card.id)
  return [card.preset, of(card), ...copies.map(of)].join('|')
})
// The one the address names is not on the board. Known only once the board was read, of the
// project the address means: a board that could not be read, or another project's, holds nobody.
const offBoard = computed(() => Boolean(
  loaded.value && board.value && !error.value && props.settled && props.selectedId && !selected.value,
))
const pullRequestSessionId = computed(() => selected.value?.id ?? (offBoard.value ? props.selectedId : ''))
const ask = computed(() => (selected.value?.state === 'waiting_user' ? selected.value.commission?.ask ?? null : null))
// What it has done is its familiar's record: one another familiar started, and a copy, have none of
// their own (what they did is part of the thing they were started for, or of the one they copy).
// What was said in it is shown here only where the agency does not have it.
const views = computed(() => VIEWS.filter(name => (name === 'resume' ? Boolean(selected.value?.agent_id) : name !== 'talk' || !isInAgency(selected.value))))
watch(views, allowed => {
  if (!allowed.includes(view.value)) view.value = 'doing'
})
// Each is opened at its work; one that carries messages at those, as any other's are opened in the agency.
watch(() => selected.value?.id, id => { if (id) view.value = isInAgency(selected.value) ? 'doing' : 'talk' })
// A leader, and one that works in a project or on its own, is dismissed; not one that was already.
const dismissable = computed(() =>
  ['project', 'line', 'single', 'dialogue'].includes(selected.value?.kind ?? '') && selected.value?.shelved !== 'dismissed')
// The members of its project the one chosen can be merged into: those that take work, itself apart.
// Only a member is merged, and only into a member: a leader is neither.
const mergeTargets = computed(() => {
  const card = selected.value
  if (!card || props.project === null || card.kind !== 'line' || card.shelved) return []
  return members.value.filter(item => item.kind === 'line' && item.id !== card.id && !item.shelved)
})
// What NekoPower asks of a commission of this project before it starts anywhere (as the home
// page asks it): whether another familiar is to do what waits for the one chosen, busy with
// something else, and whether the project gets a leader.
const { asks: allBesides, load: loadBesides } = useBesideAsks(computed(() => (props.project !== null ? board.value : null)))
const besides = computed(() => allBesides.value.filter(item => !item.leader && item.beside === selected.value?.id))
const leaderAsks = computed(() => allBesides.value.filter(item => item.leader && item.project === props.project))
const { busyOf: besideBusyOf, failedOf: besideFailedOf, answer: answerBeside } = useBesideAnswers(
  () => Promise.all([load(), loadBesides()]),
)
const shownTitle = computed(() => {
  const card = selected.value
  if (!card) return ''
  const key = `power.home.presets.${card.preset}`
  return card.title || (te(key) ? t(key) : card.label || card.preset)
})
/** Why the model set for its kind could not be used, in words; the code itself where the page has none for it. */
const fallbackReason = computed(() => {
  const code = selected.value?.model_fallback ?? ''
  const key = `power.roles.fallbacks.${code}`
  return te(key) ? t(key) : code
})

async function load() {
  const mine = ++turn
  if (timer) clearTimeout(timer)
  timer = null
  let wait = POLL_MS
  try {
    const answer = await getProjectBoard(props.project, board.value?.revision)
    if (mine !== turn) return
    if (!answer.unchanged) board.value = answer
    error.value = ''
    if (Date.now() - libraryAt >= LIBRARY_EVERY_MS) {
      libraryAt = Date.now()
      libraryTurn.value += 1
    }
  } catch (failure) {
    if (mine !== turn) return
    error.value = describeConsoleError(failure, t, te)
    wait = POLL_FAILED_MS
  } finally {
    if (mine === turn) {
      loaded.value = true
      if (alive && !document.hidden) timer = setTimeout(() => void load(), wait)
    }
  }
}

/** Do one thing to the familiar's task, then show where it stands; `done` is said when it took. */
async function act(name: string, work: () => Promise<unknown>, done = '', words = describeConsoleError): Promise<boolean> {
  busy.value = name
  note.value = ''
  let took = true
  try {
    await work()
    error.value = ''
    note.value = done
  } catch (failure) {
    took = false
    error.value = words(failure, t, te)
  }
  const failed = error.value
  await load()
  if (!took) error.value = failed
  busy.value = ''
  return took
}

let sentenceVersion = 0
watch(sentence, () => { sentenceVersion += 1 }, { flush: 'sync' })
watch(() => props.selectedId, () => { sentenceVersion += 1 }, { flush: 'sync' })

async function tell() {
  const commission = selected.value?.commission
  const text = sentence.value.trim()
  if (!commission || !text || busy.value) return
  const mine = sentenceVersion
  if (await act('tell', () => tellCommission(commission.id, text), t('power.space.familiars.sent'))) {
    if (sentenceVersion === mine) sentence.value = ''
  }
}

async function redirect() {
  const commission = selected.value?.commission
  const text = sentence.value.trim()
  if (!commission || !text || busy.value) return
  const mine = sentenceVersion
  if (await act('redirect', () => redirectCommission(commission.id, text), t('power.space.familiars.redirected'))) {
    if (sentenceVersion === mine) sentence.value = ''
  }
}

const describeSideAskError: typeof describeConsoleError = (failure, translate, exists) => {
  const marked = failure as { __ephemeralFailed?: boolean; detail?: string } | null
  if (marked && marked.__ephemeralFailed) {
    return marked.detail
      ? translate('power.space.familiars.sideAskFailedDetail', { detail: marked.detail })
      : translate('power.space.familiars.sideAskFailed')
  }
  return describeConsoleError(failure, translate, exists)
}

async function askSide() {
  const commission = selected.value?.commission
  const text = sentence.value.trim()
  if (!commission || !text || busy.value) return
  const mine = sentenceVersion
  let replyText = ''
  const ok = await act('ephemeral', async () => {
    const res = await askEphemeralCommission(commission.id, text)
    const errDetail = typeof res.error === 'string' ? res.error.trim() : ''
    const trimmed = String(res.answer ?? res.text ?? '').trim()
    if (errDetail || res.cancelled || !trimmed) {
      throw { __ephemeralFailed: true, detail: errDetail }
    }
    replyText = trimmed
  }, '', describeSideAskError)
  if (ok && replyText) {
    sideAnswer.value = { commissionId: commission.id, text: replyText }
    if (sentenceVersion === mine) sentence.value = ''
  }
}

async function answer(given: GivenAnswer) {
  const commission = selected.value?.commission
  // One answer to a question: nothing more is sent while one is on its way.
  if (!commission || !saysSomething(given) || busy.value) return
  const asked = ask.value
  const whose = selected.value?.id ?? ''
  let lost = ''
  if (answered.value?.id === whose) answered.value = null
  const took = await act(answeringAs(given), async () => { lost = await sendAnswer(commission.id, given, asked, t) }, '', describeAnswerError)
  // The answer is in; the sentence that was to go with it was not taken.
  if (took && lost) answered.value = { id: whose, said: lost }
}

async function stop() {
  const commission = selected.value?.commission
  if (!commission) return
  await act('stop', () => stopCommission(commission.id), t('power.space.familiars.stopped'))
  stopping.value = false
}

/** Dismiss the chosen familiar: it takes no work until it is recalled from the library, and nothing of it is removed. */
async function dismiss() {
  const card = selected.value
  if (!card || busy.value) return
  dismissError.value = ''
  // In the words for dismissing where the pages have some for why it was not.
  const words: typeof describeConsoleError = (failure, translate, exists) => {
    const code = consoleErrorCode(failure)
    return code && exists(`power.errors.dismiss_${code}`) ? translate(`power.errors.dismiss_${code}`) : describeConsoleError(failure, translate, exists)
  }
  const took = await act('dismiss', () => dismissFamiliar(card.id), t('power.space.familiars.dismissed', { name: card.name }), words)
  if (!took) {
    // In the dialog of the one that was to be dismissed, while it is open: another may be
    // chosen by now, whose dialog says nothing of this one; and a dialog that was closed
    // meanwhile (another was chosen, and then this one again) is opened anew with nothing in it.
    if (props.selectedId === card.id && dismissing.value) dismissError.value = error.value
    return
  }
  dismissing.value = false
  libraryTurn.value += 1
}

function askMerge() {
  mergeError.value = ''
  // The first of them, where the one that was chosen last is not among them any more.
  if (!mergeTargets.value.some(card => card.id === mergeInto.value)) mergeInto.value = mergeTargets.value[0]?.id ?? ''
  merging.value = true
}

/** Merge the chosen member into another of its project: that one takes over all it did and had, and is shown then. */
async function merge() {
  const card = selected.value
  const into = mergeTargets.value.find(item => item.id === mergeInto.value)
  if (!card || !into || busy.value) return
  mergeError.value = ''
  // In the words for merging where the pages have some for why it was not.
  const words: typeof describeConsoleError = (failure, translate, exists) => {
    const code = consoleErrorCode(failure)
    return code && exists(`power.errors.merge_${code}`) ? translate(`power.errors.merge_${code}`) : describeConsoleError(failure, translate, exists)
  }
  const done = t('power.space.familiars.merged', { name: card.name, into: into.name })
  const took = await act('merge', () => mergeFamiliar(card.id, into.id), done, words)
  if (!took) {
    // In the dialog of the one that was to be merged, while it is open (as of a dismissal).
    if (props.selectedId === card.id && merging.value) mergeError.value = error.value
    return
  }
  merging.value = false
  // The one that was merged is no familiar of its own any more: the one that took it over is shown.
  if (props.selectedId === card.id) {
    // (Choosing another clears what is said: this is said of the one that is shown then.)
    carried = { id: into.id, said: done }
    emit('select', into.id)
  }
}

/** Return the name a slot of the model panel is shown by, with the model it holds. */
function slotName(slot: RoleModelSlot): string {
  if (!slot.name) return t('power.roles.goneSlot')
  return slot.model ? `${slot.name} (${slot.model})` : `${slot.name} · ${t('power.roles.slotEmpty')}`
}

async function readSlots() {
  // Of this opening of the editor, as the kinds are.
  const turn = editorTurn
  const mine = () => editorTurn === turn && editing.value
  slotsRead.value = false
  let read: RoleModelSlot[] = []
  try {
    read = (await getRoleModels()).slots
  } catch {
    // Not read: what is set stays the one choice beside none, and its card can be written all the same.
  }
  if (!mine()) return
  // The one that is set stays among them, also when the model panel has it no more: so that the setting can be read.
  if (opened.model && !read.some(slot => slot.slot_id === opened.model)) {
    read = [{ slot_id: opened.model, name: '', source: '', host_api: null, model: null, configured: false, free: false, error_code: null }, ...read]
  }
  slots.value = read
  slotsRead.value = true
}

/** Return the name a kind of familiar is shown by: the page's own for a built-in one, else the template's. */
function kindName(preset: string, label = ''): string {
  const key = `power.home.presets.${preset}`
  return te(key) ? t(key) : label || kindOf(preset)?.label || preset
}

async function readRuntimes() {
  const turn = editorTurn
  try {
    const read = (await getRuntimes()).runtimes
    if (editorTurn === turn) runtimes.value = read
  } catch {
    // Not read: nothing is said of what the runtime does with a change, and the card can be written all the same.
  }
}

async function readKinds() {
  // Of this opening of the editor: one that was closed and opened again meanwhile, for the same
  // familiar too, reads its own list, and what an earlier reading comes back with is not its.
  const turn = editorTurn
  const mine = () => editorTurn === turn && editing.value
  kindsRead.value = false
  // What was read for the editor before is another familiar's, maybe another project's: nothing
  // is chosen, nor said of what a kind can do, by that list while this one is read.
  templates.value = []
  try {
    const read = (await getTemplates(props.project)).templates
    if (mine()) templates.value = read
  } catch {
    // Not read: the kind it is stays the one choice, and its card can be written all the same.
    if (mine()) templates.value = []
  }
  if (mine()) kindsRead.value = true
}

function edit() {
  const card = selected.value
  if (!card) return
  Object.assign(opened, {
    id: card.id, name: card.name, title: card.title, duty: card.duty, summary: card.summary ?? '', preset: card.preset, kind: card.kind,
    runtime: card.runtime ?? '', model: card.model_set ?? '',
  })
  Object.assign(draft, { name: opened.name, title: opened.title, duty: opened.duty, summary: opened.summary, preset: opened.preset, model: opened.model })
  editorTurn += 1
  cardError.value = ''
  editing.value = true
  if (kindChanges.value) void readKinds()
  if (modelSettable.value) void readSlots()
  if (opened.runtime) void readRuntimes()
}

async function saveCard() {
  if (!opened.id) return
  // Only the lines the user changed, told by what the editor was opened with: the board is read
  // anew every two seconds, and a line a review wrote meanwhile is not the user's to overwrite.
  const trimmedName = draft.name.trim()
  const nameChanged = renameable.value && trimmedName !== opened.name
  const newName = nameChanged ? trimmedName : ''
  const lines: { title?: string; duty?: string; summary?: string } = {}
  if (draft.title !== opened.title) lines.title = draft.title
  if (draft.duty !== opened.duty) lines.duty = draft.duty
  if (draft.summary !== opened.summary) lines.summary = draft.summary
  const id = opened.id
  // All of what is saved, as it stands now: while a write is under way the editor may be closed and
  // opened for another familiar, whose choices are not this one's to be sent.
  const kind = kindChanges.value && draft.preset && draft.preset !== opened.preset ? draft.preset : ''
  // The slot it is set to, empty to take that away; null where it is as it was (or was not read).
  const model = modelSettable.value && slotsRead.value && draft.model !== opened.model ? draft.model : null
  const turn = editorTurn
  // Whether the editor is still the one this save began in: only then is anything said or closed there.
  const mine = () => editorTurn === turn && editing.value
  // Not taken: the editor stays open with what was typed, and why is said.
  cardError.value = ''
  if (renameable.value && !trimmedName) {
    cardError.value = t('power.home.nameRequired')
    return
  }
  if (newName) {
    if (!(await act('card', () => renameFamiliar(id, newName)))) {
      if (mine()) cardError.value = error.value
      return
    }
    if (mine()) opened.name = newName
  }
  if (Object.keys(lines).length) {
    if (!(await act('card', () => writeCard(id, lines)))) {
      if (mine()) cardError.value = error.value
      return
    }
    if (mine()) Object.assign(opened, lines)
  }
  if (kind) {
    // After its card: a kind that is not taken leaves the lines that were, written.
    let atWork = false
    const change = async () => {
      atWork = (await changeDuty(id, kind)).at_work
    }
    if (!(await act('card', change))) {
      if (mine()) cardError.value = error.value
      return
    }
    note.value = t(atWork ? 'power.space.familiars.presetChangedAtWork' : 'power.space.familiars.presetChanged')
    // Its kind is the one chosen by now: not sent again should what follows not be taken.
    if (mine()) opened.preset = kind
  }
  if (model !== null) {
    // After its card and its kind: one that is not taken leaves those that were, written.
    let atWork = false
    const set = async () => {
      atWork = (await setFamiliarModel(id, model || null)).at_work
    }
    // In the words for a model where the pages have some for why it was not set: why a slot will not do among them.
    const words: typeof describeConsoleError = (failure, translate, exists) => {
      const code = consoleErrorCode(failure)
      const key = [`power.errors.model_${code}`, `power.roles.fallbacks.${code}`].find(each => code && exists(each))
      return key ? translate(key) : describeConsoleError(failure, translate, exists)
    }
    const said = note.value
    if (!(await act('card', set, '', words))) {
      if (mine()) cardError.value = error.value
      return
    }
    if (mine()) opened.model = model
    const how = model ? (atWork ? 'modelChangedAtWork' : 'modelChanged') : 'modelCleared'
    note.value = [said, t(`power.space.familiars.${how}`)].filter(Boolean).join(' ')
  }
  if (mine()) {
    // Keep the editor open if the user typed newer changes while this save was in flight.
    const hasUnsavedDraft =
      (renameable.value && draft.name.trim() !== opened.name)
      || draft.title !== opened.title
      || draft.duty !== opened.duty
      || draft.summary !== opened.summary
      || (kindChanges.value && Boolean(draft.preset) && draft.preset !== opened.preset)
      || (modelSettable.value && slotsRead.value && draft.model !== opened.model)
    if (!hasUnsavedDraft) editing.value = false
  }
}

// The one its card asks about or has something under way with: at work on it, the host has it stand otherwise meanwhile, and the
// board shows another or none. It is shown as it was until that is over, with what comes of it.
const treeHeld = ref<BoardTree | null>(null)
const treeShown = computed(() => treeHeld.value ?? selected.value?.tree ?? null)
function onDelivering(tree: string, active: boolean) {
  if (active && treeShown.value?.id === tree) treeHeld.value = treeShown.value
  else if (!active && treeHeld.value?.id === tree) treeHeld.value = null
}
// Its familiar off the board, the card is gone with it, and cannot say any more that it is over.
watch(() => selected.value !== null, there => { if (!there) treeHeld.value = null })

function treeChanged(tree: string, said: string, prUrl = '') {
  treeSaid.value = { tree, said, prUrl }
  if (prUrl) void loadPullRequest()
  void load()
}

function refreshDeliveredPullRequest(sessionId: string) {
  if (sessionId === pullRequestSessionId.value) void loadPullRequest()
}

async function loadPullRequest() {
  const id = pullRequestSessionId.value
  const read = ++pullRequestRead
  readingPullRequest.value = Boolean(id)
  if (!id) return
  try {
    const result = await getFamiliarPullRequest(id)
    if (alive && read === pullRequestRead && pullRequestSessionId.value === id) {
      pullRequest.value = result.pull_request
      pullRequestReadFailed.value = false
    }
  } catch {
    if (alive && read === pullRequestRead && pullRequestSessionId.value === id) {
      pullRequestReadFailed.value = true
    }
  } finally {
    if (alive && read === pullRequestRead) readingPullRequest.value = false
  }
}

/** One more familiar, or a leader, was made: shown at once, and up close. */
async function crewChanged(sessionId: string) {
  const project = props.project
  await load()
  // Another project was opened meanwhile: the new one is not among its familiars.
  if (props.project === project) emit('select', sessionId)
}

function onVisibility() {
  if (document.hidden || !alive) return
  // (Nothing was read while the page was not looked at: who is in the library may be others by now.)
  libraryAt = Date.now()
  libraryTurn.value += 1
  void load()
}

watch(() => props.project, () => {
  board.value = null
  loaded.value = false
  void load()
}, { immediate: true })
watch(() => props.selectedId, () => {
  // The editor was opened for the one the user has left.
  editing.value = false
  dismissing.value = false
  dismissError.value = ''
  merging.value = false
  mergeError.value = ''
  note.value = carried.id === props.selectedId ? carried.said : ''
  carried = { id: '', said: '' }
  treeSaid.value = { tree: '', said: '', prUrl: '' }
  treeHeld.value = null
  sentence.value = ''
  sideAnswer.value = null
  pastView.value = 'talk'
})
watch(pullRequestSessionId, () => {
  pullRequest.value = null
  pullRequestReadFailed.value = false
  void loadPullRequest()
})
document.addEventListener('visibilitychange', onVisibility)
onBeforeUnmount(() => {
  alive = false
  document.removeEventListener('visibilitychange', onVisibility)
  if (timer) clearTimeout(timer)
})
</script>

<style scoped>
.familiars-pane {
  display: flex;
  flex-direction: column;
}

.members {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(232px, 1fr));
  gap: var(--nk-s-3);
}

.members .chosen {
  border-color: var(--nk-primary);
  box-shadow: 0 0 0 3px var(--nk-primary-soft), var(--nk-lit-glow);
}

.pick-hint {
  margin: var(--nk-s-4) 0 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
}

.muted {
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
  margin: 0;
}

.status-note {
  color: var(--nk-primary-ink);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.5;
  margin: 0;
}

.shelved-note {
  margin: var(--nk-s-2) 0 0;
  color: var(--nk-warn);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.5;
}

.tree-said {
  margin: var(--nk-s-2) 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.6;
}

.kind-hint {
  width: 100%;
  margin: var(--nk-s-1) 0 0;
  color: var(--nk-warn);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.6;
}

.kind-hint.muted {
  color: var(--nk-ink-2);
}

/* ── Familiar detail view ── */
.detail {
  margin-top: var(--nk-s-4);
  padding: var(--nk-s-5);
}

.detail :deep(.tree) {
  background: var(--nk-surface-sunken);
  box-shadow: none;
}

.detail__head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--nk-s-3);
}

.detail__identity {
  flex: 1 1 200px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.detail h3 {
  margin: 0;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.detail__sub {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.tools {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  flex-shrink: 0;
}

.tools .el-button + .el-button {
  margin-left: 0;
}

/* ── Pure-typography key-value metadata strip (zero pill capsules) ── */
.facts {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-5);
  margin: var(--nk-s-3) 0 0;
  padding: var(--nk-s-3) 0;
  border-top: 1px solid var(--nk-line);
  font-size: var(--nk-fs-sm);
}

.facts > div {
  display: inline-flex;
  align-items: baseline;
  gap: var(--nk-s-2);
  min-width: 0;
}

.facts dt {
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  flex: none;
}

.facts dd {
  margin: 0;
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  overflow-wrap: anywhere;
}

.fact-model {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0 var(--nk-s-2);
}

.fact-mono {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink);
}

.fact-num {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-weight: 500;
}

.set-by-user {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
  color: var(--nk-primary-ink);
}

.set-by-user::before {
  content: "·";
  margin-right: 6px;
  color: var(--nk-ink-3);
  font-weight: 400;
}

.fell-back {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
  color: var(--nk-warn);
  cursor: help;
}

.fell-back::before {
  content: "·";
  margin-right: 6px;
  color: var(--nk-ink-3);
  font-weight: 400;
}

/* ── Sub-view tab strip (matching .nk-tabs) ── */
.views {
  display: flex;
  gap: var(--nk-s-1);
  margin: var(--nk-s-4) 0 var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
  overflow-x: auto;
  scrollbar-width: none;
}

.view {
  position: relative;
  flex: none;
  height: 38px;
  padding: 0 var(--nk-s-3);
  border: 0;
  background: transparent;
  color: var(--nk-ink-2);
  font-family: var(--nk-font);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: calc(var(--nk-ls, 1) * .1em);
  cursor: pointer;
  transition: color var(--nk-t-fast) var(--nk-ease);
}

.view:hover {
  color: var(--nk-ink);
}

/* As large as the tabs it stands beside; its line is drawn only when it is pointed at, so as not to double the strip's own. */
.views > .to-agency {
  flex: none;
  align-self: center;
  margin-inline-start: auto;
  border-bottom-color: transparent;
  font-size: var(--nk-fs-sm);
}

.views > .to-agency:hover {
  border-bottom-color: var(--nk-primary);
}

.view:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
  border-radius: var(--nk-r-mark);
}

.view.on {
  color: var(--nk-ink);
}

.view.on::after {
  content: "";
  position: absolute;
  left: var(--nk-s-2);
  right: var(--nk-s-2);
  bottom: 0;
  height: 3px;
  border-radius: 3px 3px 0 0;
  background: var(--nk-primary);
}

/* ── Doing view ── */
.doing-view {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
}

.doing-block--divided {
  padding-top: var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.detail h4 {
  margin: 0 0 var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: calc(var(--nk-ls, 1) * .12em);
  font-weight: 500;
  color: var(--nk-ink-3);
}

.commission-title {
  font-weight: 500;
  color: var(--nk-ink);
}

.text {
  margin: 0;
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  line-height: 1.7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.say {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  margin-top: var(--nk-s-3);
}

.say .el-input {
  flex: 1 1 220px;
  min-width: 0;
}

.say__btns {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
}

.say__btns .el-button + .el-button {
  margin-left: 0;
}

.say--foot {
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.side-answer {
  margin-top: var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-3) calc(var(--nk-s-4) + 3px);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  box-shadow: none;
}

.side-answer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2);
  margin-bottom: var(--nk-s-1);
}

.side-answer-label {
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.side-close {
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: 50%;
  padding: 0;
  background: transparent;
  cursor: pointer;
  color: var(--nk-ink-3);
  transition: background-color var(--nk-t-fast) var(--nk-ease), color var(--nk-t-fast) var(--nk-ease);
}

.side-close:hover {
  background: var(--nk-primary-soft);
  color: var(--nk-ink);
}

.side-close__icon {
  width: 16px;
  height: 16px;
}

.besides {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  margin-top: var(--nk-s-3);
}

.grow {
  flex: 1;
}

.block {
  margin-bottom: var(--nk-s-3);
}

.pr-link {
  margin-left: 6px;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-primary-ink);
  text-decoration: none;
  word-break: break-all;
}

.pr-link:hover {
  text-decoration: underline;
}

@media (max-width: 768px) {
  .detail {
    padding: var(--nk-s-4);
  }

  .members {
    grid-template-columns: minmax(0, 1fr);
  }

  .tools {
    width: 100%;
    justify-content: flex-end;
  }
}

@media (prefers-reduced-motion: reduce) {
  .view,
  .side-close {
    transition: none;
  }
}
</style>
