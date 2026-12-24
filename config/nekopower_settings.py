# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Budgets and limits of the NekoPower host (``nekopower/host/``).

Design: ``docs/design/nekopower-rewrite.md``, sections 5, 6 and 10. Token
budgets bound text that reaches a model; they are applied with
``utils.tokenize.truncate_to_tokens``, never by counting characters.
"""

import os

from config.native_runtime import (
    INTERNAL_SENSITIVE_ENV_NAMES,
    INTERNAL_SENSITIVE_ENV_PREFIXES,
    INTERNAL_SENSITIVE_ENV_TOKENS,
    PROTECTED_USER_ENV_NAMES,
    PROTECTED_USER_ENV_PREFIXES,
)

# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

DISPATCH_FIRST_ROUND_SECONDS = 1.0
"""How long ``dispatch`` waits for the first round before answering "received".
The first round is local (duplicates, keyword and BM25 candidates, whether a
task agent can be started), with two small-model calls it may make: while
there is work the sentence may be about, what it does with it
(``UNDER_WAY_READ_SECONDS``); and when nothing matches locally and no task
agent can be started, the coarse screen. A conclusion that comes too late
for this is reported to her once it is in."""

TASK_TOOL_TIMEOUT_SECONDS = 2.5
"""How long the main dialogue's task tools wait for the agent process, for
the whole request from connecting to the last byte of the answer. The host
answers a dispatch within ``DISPATCH_FIRST_ROUND_SECONDS`` and a query at
once; the rest is room for the local request. When it runs out she is told
that the task system did not respond, never that the task was taken."""

ASK_TASK_AGENT_TOOL_TIMEOUT_SECONDS = 30.0
"""How long the main dialogue's ``ask_task_agent`` waits for the agent process,
for the whole request. Unlike the other two task tools it waits for a model:
a read-only copy of the asked session answers (``Host.side_ask``). The host
gives the answer ``ASK_TASK_AGENT_ANSWER_TIMEOUT_SECONDS`` of this, so that a
slow answer comes back as "no answer in time" rather than as no response."""

ASK_TASK_AGENT_ANSWER_TIMEOUT_SECONDS = 25.0
"""How long the host waits for the asked session's read-only copy to answer."""

ASK_TASK_AGENT_QUESTION_MAX_TOKENS = 400
"""Cap on the question the main dialogue asks a session, as sent to its copy."""

ASK_TASK_AGENT_TARGET_MAX_TOKENS = 120
"""Cap on the description of the session to ask, as the router reads it."""

ASK_TASK_AGENT_ANSWER_MAX_TOKENS = 600
"""Cap on the answer handed back to her; a longer one is cut there and said to be cut."""

ASK_TASK_AGENT_COPY_MAX_OUTPUT_TOKENS = 1_200
"""Output cap of the copy that answers: the answer, and as much again for what the
model of the asked session thinks first, where that counts as output. An answer
that stops at this cap is handed on as far as it goes."""

ASK_TASK_AGENT_ROUTE_POOL = 60
"""How many sessions of task agents, the ones last in use first, the router
looks through. Only those that may be asked count: neither expired ones nor
external chats take up any of it."""

ASK_TASK_AGENT_ROUTE_CHATS = 500
"""The same for the external chats (groups and private chats), counted apart:
a chat that has been quiet for long is found however many tasks were worked
on since. One that is left out can neither be found nor keep another of its
platform from looking like the only one, so this is only there to bound the
work, far above how many chats there are."""

ASK_TASK_AGENT_ROUTE_MIN_SCORE = 0.6
"""The router asks the best-matching session only when it holds at least this
share of the description's words that any session has (each word weighed by
how few sessions have it, as BM25 weighs them), and at least one of the words
that say more than a kind of session or a platform, if there are any ..."""

ASK_TASK_AGENT_ROUTE_MARGIN = 0.25
"""... and is ahead of the next one by this much. Otherwise nobody is asked:
she gets the best candidates back, to ask again by id or ask the user."""

ASK_TASK_AGENT_ROUTE_CANDIDATES = 5
"""How many candidates she is shown when the description does not settle it."""

ASK_TASK_AGENT_ROUTE_CANDIDATES_EACH = 2
"""How many of those places are kept for sessions of the kind and platform the
description names, and as many for others that share its other words: neither
sort crowds the other out. The rest go by score."""

ASK_TASK_AGENT_CANDIDATE_MAX_TOKENS = 40
"""Cap on what the line of a candidate session says after its id (the id is whole)."""

ASK_TASK_AGENT_CHAT_NAME_MAX_TOKENS = 16
"""Cap on a chat's name in that line and in the one that says which session answered,
so that a long name leaves room for whose session it is."""

MAIN_ASK_TASK_AGENT_PER_HOUR = 40
"""Default hourly cap on the main dialogue asking a session (``ask_task_agent``),
counted globally, in a pool of its own (not that of
``MESSENGER_MAIN_SIDE_ANSWER_PER_HOUR``). Adjustable from 1 to 100
(``ask_task_agent_max_per_hour``)."""

DISPATCH_TEXT_MAX_TOKENS = 600
"""Cap on the sentence she dispatches, as stored and as shown to the decision model."""

DISPATCH_USER_TEXT_MAX_TOKENS = 800
"""Cap on the user's own words that come with a dispatch."""

AGENCY_COMMISSION_TEXT_MAX_TOKENS = 4000
"""The most the user may write to a session in the agency at once (a ``console`` commission). All of
it is kept, shown in the journal and given to the task agent whole, once; what is longer is refused
(``too_long``), never cut."""

COMMISSION_TITLE_MAX_TOKENS = 24
"""Cap on a commission's title (derived from the dispatched sentence)."""

DUPLICATE_SIMILARITY = 0.7
"""Token-set similarity at or above which a dispatch repeats an active commission."""

DUPLICATE_SIMILARITY_SAME_USER_TEXT = 0.4
"""The same bar when the user's words are identical to the active commission's."""

SUPPLEMENT_MIN_OVERLAP = 0.15
"""Least similarity for a sentence to count as being about an active commission."""

# ---------------------------------------------------------------------------
# Turn check
# ---------------------------------------------------------------------------

TURN_CHECK_ENABLED = True
"""Whether a turn in which she called no task tool is checked afterwards
(design section 6.4). Off means nothing she only says is ever acted on."""

TURN_CHECK_INTENT_THRESHOLD = 0.2
"""The gate in front of the turn check, the one the analyzer had. The score is
what the small model that reads the user's input already gave for "needs
something outside the conversation" (0 to 1). A turn is checked unless that
score is known and below this value and no plugin keyword matches either; a
missing score never holds a turn back."""

TURN_CHECK_USER_TEXT_MAX_TOKENS = 300
"""Cap on the user's sentence shown to the turn check."""

TURN_CHECK_REPLY_MAX_TOKENS = 300
"""Cap on her reply shown to the turn check; the end of a long reply is kept
out, the opening is what says whether she agreed or declined."""

TURN_CHECK_BEFORE_MAX_TOKENS = 100
"""Cap on what she had said before the user's sentence, shown so that a short
"go ahead" can be told apart; the end is kept, where her question stands."""

TURN_CHECK_OUTPUT_MAX_TOKENS = 120
"""``max_completion_tokens`` of the turn check: a verdict and one sentence."""

TURN_CHECK_TASK_MAX_TOKENS = 60
"""Cap on the task the turn check names, as quoted back to her."""

TURN_CHECK_STATUS_ANSWER_SECONDS = 60.0
"""How long after her question about her tasks was answered with one that is
done a claim that something is done, which no task matches, gets the softer
notice (if she meant those, nothing to do; if something else, put it right)
instead of "no record". Only the next check of her turns may use it; the
answer comes within the turn, and the check follows its end within seconds."""

SELF_SETTINGS_TURN_CHECK_TTL_SECONDS = 60.0
"""Maximum wall-clock age of a queued self-settings turn-check handoff or
external fallback before it is dropped as stale."""

TOOLKIT_TURN_CHECK_TTL_SECONDS = 60.0
"""How long the post-turn check of something she can do herself (the
``builtin`` scope) stays good: past it no follow-up wakes her, and the
follow-up turn may use the toolkit only within it."""

SELF_SETTINGS_CLAIMED_DONE_RECENT_SECONDS = 120.0
"""Maximum age of an applied self-settings ledger record that satisfies a
``claimed_done`` turn check without flagging a missing change."""

QUESTION_TEXT_MAX_TOKENS = 300
"""Cap on a commission's question as it is put to her to pass on."""

PERMISSION_SUBJECT_MAX_TOKENS = 160
"""Cap on the command, path or name a permission question quotes. A longer one
keeps its beginning and its end with a mark in between that says the middle
was left out. It is the part that gives way: the answers on offer and the
instruction to hand the answer back come after it, and with this cap the
whole sentence stays within ``QUESTION_TEXT_MAX_TOKENS`` in every language."""

PERMISSION_SUBJECT_MIN_TOKENS = 24
"""The least room that part is given in one line of a query answer or a
brief, mark included."""

# ---------------------------------------------------------------------------
# What the decision model is shown
# ---------------------------------------------------------------------------

DECISION_LEDGER_ROWS = 3
"""Ledger rows shown to the fine selection ("the two or three related ones")."""

DECISION_LEDGER_ROW_MAX_TOKENS = 60
"""Cap on one ledger row in the fine-selection prompt."""

PREFERENCE_PROMPT_MAX_TOKENS = 300
"""Cap on the task preferences injected into the fine selection and into a
task agent's instructions (design section 5.1)."""

PREFERENCE_TEXT_MAX_TOKENS = 100
"""Cap on a single stored preference. Raised from 60 to 100 so feedback notes
can keep both the rule and its reason/boundary without mid-sentence clipping;
``PREFERENCE_PROMPT_MAX_TOKENS`` stays 300 so total prompt cost is unchanged."""

PREFERENCE_INFERRED_THRESHOLD = 2
"""Observations an inferred preference needs before it takes effect."""

PREFERENCE_SAME_TENDENCY_SIMILARITY = 0.5
"""Token-set similarity at or above which two inferred observations count as
the same tendency."""

# ---------------------------------------------------------------------------
# Query
# ---------------------------------------------------------------------------

QUERY_LEDGER_ROWS = 8
"""Most commissions one query answer lists."""

QUERY_RESULT_MAX_TOKENS = 860
"""Cap on the text of one query answer. (Raised by 340 from 520 when a
commission under way came to be told with where it is at,
``QUERY_PROGRESS_MAX_TOKENS``: room for two such lines at their longest, or
six to nine at what such a line measured, 36 to 50 tokens more, so the other
commissions are not left out for them.)"""

QUERY_ROW_MAX_TOKENS = 100
"""Cap on one commission line in a query answer: its title, where it stands,
what it used so far (``QUERY_USAGE_MAX_TOKENS``) and what came of it."""

QUERY_PROGRESS_MAX_TOKENS = 170
"""Room in the line of a commission under way for where it is at, on top of
``QUERY_ROW_MAX_TOKENS``: what its task agent is doing right now (as the
HUD shows it, ``BOARD_DOING_MAX_TOKENS`` at most) and the latest milestone it
reported (``MILESTONE_MAX_TOKENS``), each with its label (some 20 tokens
for both in the longest language): 60 + 80 + 20, and a little to spare. Only
a line that says either of them is given this room. Read from the ledger; no
model is asked."""

QUERY_DETAIL_MILESTONE_MAX_TOKENS = 200
"""Cap on the latest milestone a task agent reported, inside a
single-commission detail view."""

QUERY_PERMISSION_ROW_MAX_TOKENS = 150
"""Cap on the line of a commission that waits for a permission. It names what
is to be allowed and lists the answers on offer, which in some languages do
not fit in ``QUERY_ROW_MAX_TOKENS`` next to a title of full length. (Raised
by 10 when the answers words can give came to be listed apart from those the
buttons give: about that much longer in every language.)"""

QUERY_USAGE_MAX_TOKENS = 16
"""Room in a commission line for what the commission used so far (a number
of tokens, in a few words). The caps above were raised by about this much
when it was added, so a line says as much of its commission as before."""

QUERY_RECENT_SECONDS = 24 * 3600.0
"""How far back finished commissions are still listed by a query."""

QUERY_DETAIL_MAX_TOKENS = 1500
"""Cap on the text of a single-commission detail view looked up by id.
(Raised by 300 from 1200 when the view came to tell what the task agent is
doing (``BOARD_DOING_MAX_TOKENS``) and its latest milestone
(``QUERY_DETAIL_MILESTONE_MAX_TOKENS``), each on a line with its label: the
view is cut from its end, and the end of a question or of a result, which
come after them, is not to be cut for them.)"""

QUERY_DETAIL_RESULT_MAX_TOKENS = 900
"""Cap on the result summary or status reason inside a single-commission detail view."""

QUERY_DETAIL_REQUEST_MAX_TOKENS = 200
"""Cap on the original dispatch text shown inside a single-commission detail view."""

FOLLOW_UP_RECENT_SECONDS = 24 * 3600.0
"""How long after a commission a task agent worked on is over a sentence that
adds to it still goes on with it, in its session: those that ended within
this are shown to the reading of a sentence (``UNDER_WAY_READ_ENDED_ROWS``).
A sentence about something longer ago is a commission of its own (unless its
project takes it). A session that is over is not gone on with by this either,
whatever this is set to (``SESSION_SINGLE_LIFETIME_DAYS``)."""

FOLLOW_UP_ROWS = 8
"""Most commissions that are over that are looked up for it, before those whose
session is over are left out."""

# ---------------------------------------------------------------------------
# The orchestrator: which task agent a new commission goes to
# ---------------------------------------------------------------------------
# Measured on the built-in free tier only (the scenarios in
# ``tests/unit/nekopower/fixtures/orchestrator_scenarios.json``). Another
# small model may want other numbers.

ORCHESTRATOR_MIN_HITS = 2
"""Least number of a sentence's own words (function words and particles left
out) that must occur in what a project or a loose task agent is about for the
sentence to be held against it at all. With fewer in every one of them the
commission is a loose one of its own, and no model is asked: most one-off
requests end here. Lower, and more one-off requests cost a call of the small
model; higher, and more follow-ups in other words are missed."""

ORCHESTRATOR_ATTACH_SCORE = 0.75
ORCHESTRATOR_ATTACH_HITS = 5
ORCHESTRATOR_ATTACH_MARGIN = 0.1
"""When a match is clear enough to attach a sentence without asking the small
model: this share of the sentence's own words (weighed) occurs there, on this
many words at least, and the next best match is this far behind. High on
purpose: a sentence attached to work it has nothing to do with is worked on
with what was said about something else, which does more harm than one task
agent too many."""

ORCHESTRATOR_CANDIDATES_SHOWN = 4
"""How many of the best matches the small model is shown."""

ORCHESTRATOR_CANDIDATE_MAX_TOKENS = 90
"""Cap on the line one project or loose task agent is shown to the small
model as: its name or title, what it does, what it did lately."""

ORCHESTRATOR_OUTPUT_MAX_TOKENS = 60
"""Cap on the small model's answer: a number and a word, as JSON."""

ORCHESTRATOR_FAMILY_MIN_OCCURRENCES = 3
"""How often the same job has to have come up, this time included, for the
loose task agents that did it to become a project. Follow-ups of one piece of
work do not count: only commissions filed as new or as the same job once
more."""

ORCHESTRATOR_SESSIONS_LOOKED_AT = 60
ORCHESTRATOR_COMMISSIONS_EACH = 3
"""How much of the ledger a sentence is held against: the sessions of the
character last in use (leaders, members and those of one commission), and of
each the commissions last worked on in it."""

ORCHESTRATOR_REQUEST_MAX_TOKENS = 300
"""Cap on what she dispatched, and on the user's own words, as the small
model is shown each. With the fixed text (about 300 tokens) and the
candidates, a request is some 1300 tokens at most."""

ORCHESTRATOR_MODEL_SLOT = "recognition"
"""The model tier of the main app the orchestrator's one request goes to:
the small, fast one. Measured on the free tier, the `memory` tier was right
more often (95% against 92% of the scenarios); it costs more on most
providers."""

ORCHESTRATOR_PEER_SHARE = 0.4
ORCHESTRATOR_PEER_HITS = 2
"""Which other loose task agents did the same thing as the one a sentence
goes with: those that match the sentence on this many words at least, with
this share of that one's score. They become members of the project with it."""

# ---------------------------------------------------------------------------
# Leaders and members of projects
# ---------------------------------------------------------------------------

ORCHESTRATOR_MEMBER_HITS = 4
"""In a project that has a leader, a commission goes to a member without
coming to the leader when it shares this many words with that member's card
and what the member did lately, the words of the project's own name left
out (every sentence that names the project shares those with every member),
and more than with any other member by ``ORCHESTRATOR_MIN_HITS``. Words as
the retrieval counts them: a word of Latin letters is one, and so is every
two characters of Chinese that stand together, so one phrase of five
characters makes four. Set where
ten scenarios and four sentences of the measurements fall apart: those that
go on with a member's work share four to eight, the others none or one."""

UNDER_WAY_READ_MODEL_SLOT = "recognition"
"""The model that reads what a dispatched sentence does with the work there is
(``LexicalDecisionModel.read_under_way``): answers what waits for the user,
stops something, adds to something, or is new. One request, asked only while
there is such work; and one more on the same model to read what an answer to a
request for approval chose (``LexicalDecisionModel._read_choice``). The small model, like the other closed questions of the
task brain; the decision model may take it over (its answer is a few labels
and numbers)."""

UNDER_WAY_READ_OUTPUT_MAX_TOKENS = 128
"""What that model may write for ``read_under_way``: one line of closed-set JSON
(what the sentence does, the numbers of the items, and an optional boolean
``also_new`` flag), with headroom for a code fence or a stop across all
``UNDER_WAY_READ_ROWS`` items."""

ANSWER_CHOICE_OUTPUT_MAX_TOKENS = 256
"""What that model may write for ``_read_choice``: one line of JSON carrying
``answers``, ``relation`` (``bare`` / ``condition_for_waiting`` /
``independent_new_task``), ``choice``, ``has_note``, a short ``split_reason``,
and an optional ``also_new_task`` clause, with headroom for CJK text and a
code fence."""

ANSWER_SPLIT_REASON_MAX_TOKENS = 80
"""Cap on the small-model ``split_reason`` forwarded to the waiting task agent
and to downstream Target 2 verification prompts."""

UNDER_WAY_READ_SECONDS = 6.0
"""How long it is read for. A reading that does not come by then, like one
that cannot be read, is taken for "new": the sentence goes on as any other,
what waits still waits, and her receipt says it was not told."""

UNDER_WAY_READ_ROWS = 12
"""How many of her commissions under way it is shown. Those that wait for the
user come first; past this many, those whose words are closest to the
sentence. A sentence is never read as stopping, adding to or answering one it
was not shown."""

UNDER_WAY_READ_ENDED_ROWS = 4
"""How many of her commissions that ended lately (``FOLLOW_UP_RECENT_SECONDS``)
it is shown, newest first: what a sentence may go on with."""

RECEIPT_LEFT_RUNNING_TITLES = 3
"""How many of what goes on, not stopped, a stop's receipt names: a stop of the
items it names while more of their project's, familiar's or plugin's work was
left out of the reading (past ``UNDER_WAY_READ_ROWS``). Past this many, the
receipt says how many there are."""

UNDER_WAY_READ_LINE_MAX_TOKENS = 120
"""How much of each item it is shown, besides its question: the title, its
project, the familiar on it, what its members are at, what came of it."""

UNDER_WAY_READ_QUESTION_MAX_TOKENS = 200
"""How much of what an item asks it is shown: the question, with the answers
on offer (for a request for approval, the command or path gives way first)."""

ORCHESTRATOR_APART_MIN_WORDS = 4
"""A sentence is told to be about something else than what a member works
on only when it says this many words of its own (as the retrieval counts
them, the project's name left out) and shares fewer than
``ORCHESTRATOR_MIN_HITS`` of them with that member's card, what it did lately
and what it is at. One that says less ("do that for the tables too") names
nothing by itself and goes on with what was said before. Set on the 38
sentences of ``tests/unit/nekopower/fixtures/beside_scenarios.json``: with
four, none of the twenty that go on with the member's work is told apart and
none of the eighteen that are about something else is missed; with three,
three of the twenty are told apart. (Those sentences were written by whoever
set this. On 48 written afterwards by a model that did not know the rule, 10
of the 24 that go on with the member's work were told apart; with sentences
that point back or add to something left out as well, 5 of them are, and 2
of the eighteen above are missed: ``orchestrator.apart_from``.)"""

LEADER_AT_MEMBERS = 3
"""The user is asked whether a project gets a leader when this many task
agents would be its members, those that take no more work counted: the third
is the leader's to start. The backstop; one whose member has too much waiting
is asked about sooner (``LEADER_WHEN_UNDER_WAY``). No rule makes a leader by
itself: one is made once the user said so (``families.LeaderWanted``)."""

AGENT_MERGED_MAX_TOKENS = 150
"""How long what a task agent is told of one that was merged into it may be,
in tokens, beside the host's note: what was on that one's card. The line that
is cut where a card is long is the last, what it had done."""

AGENT_MERGED_TOLD = 3
"""Of how many task agents that were merged into one since it last started it
is told, the earliest first; of the rest it finds what is on its record."""

STAFFING_PER_PROJECT_DAILY = 6
"""How many changes to who works on one project its task agents may propose to
the user in a day (merging, retiring, another preset, a leader), allowed or
declined: past it the next is refused without the user being asked."""

STAFFING_DECLINED_COOLDOWN_SECONDS = 24 * 3600.0
"""For how long the user is not asked again about a change to who works on a
project that they declined: a leader for it (a rule of the host or a member
asking), and what a task agent proposes of the same member."""

LEADER_IN_GIT_REPOSITORIES = False
"""Whether a project whose directory is in a git repository gets a leader
with its first commission. Off: as long as one task agent writes in a
project at a time, a leader there only adds its own requests to every
commission (two more, some 17,000 to 19,000 tokens sent and ten to twenty
seconds, measured on the free tier), so a project gets one when there is
work to hand out: a third member, a member with too much waiting, or the
user asking."""

LEADER_WHEN_UNDER_WAY = 3
"""The user is asked whether a project without a leader gets one when the
member a new commission would go to has this many under way already, or more
(counted before the new one is placed, which is not among them):
the one it is at, and those that wait for it (``families.family_is_busy``)."""

LEADER_GIT_PROBE_SECONDS = 300.0
"""How long it is remembered whether a project's directory is in a git
repository, before git is asked again."""

LEADER_FIRST_ROSTER_MAX_TOKENS = 3000
LEADER_ROSTER_MAX_TOKENS = 800
"""Caps on what a leader is told of its project's members with a commission
that opens in it: the first time (each member's card, what it did lately and
has in hand), and every time after (name, preset, state and what it takes).
Put together by the host from the ledger; no model is asked."""

LEADER_ROSTER_MEMBERS = 12
LEADER_ROSTER_LINE_MAX_TOKENS = 60
LEADER_ROSTER_SUMMARY_MAX_TOKENS = 120
LEADER_ROSTER_RESULTS_EACH = 2
"""Of that: how many members are listed (the ones last in use), and the caps
on one line (what a member takes; what came of a commission), on a member's
summary, and on how many of its late commissions are told the first time."""

LEADER_HANDED_WORK_MAX_ITEMS = 5
LEADER_HANDED_WORK_RESULT_MAX_TOKENS = 120
"""How many of the commissions a leader handed over it is told the outcome
of with the next one that opens in it, and the cap on each outcome."""

HAND_OVER_BRIEF_MAX_TOKENS = 1500
"""Cap on the brief a leader hands a commission over with, as whoever takes
it is told it."""

MEMBER_EARLIER_WORK_MAX_TOKENS = 200
"""Cap on what a member of a project is told of the directories other
members worked in (those of a family stay where they were)."""

# -- task agents that change files side by side (``nekopower/host/tree_work.py``) --

TREE_PROBE_SECONDS = 5.0
"""How long it is remembered whether a git worktree can be made for a
project's directory, where task agents are told apart that would wait for
one another (``TaskAgentManager._note_writer``). Asked anew, and not from
what is remembered, when one is made."""

WORKTREES_PER_PROJECT = 8
"""How many git worktrees one project has at a time, those waiting for the
user counted. One more is not made: its task agent works in the project's
directory, in its turn. A team's six and two more."""

LANDING_CONFLICT_ROUNDS = 3
"""How often a task agent is sent back to merge what clashed between its
worktree and the project's directory before the host gives up and its
changes stay in the worktree for the user to decide on. Counted anew when
the user asks for another try."""

LANDED_NOTE_MAX_TOKENS = 300
"""Cap on what is said of the files a landing changed: in the result of the
commission, and to the task agent at work in the project's directory."""

TREE_FILES_LISTED = 40
"""How many files a landing changed, or that clashed, are put on record and
told by name; the rest are counted."""

TREE_NOT_LANDED_MAX_TOKENS = 400
"""Cap on what is told of a worktree that was not landed: where it is, why,
and which files clashed."""

MEMBER_TREE_NOTE_MAX_TOKENS = 400
"""Cap on what a task agent is told of the worktree it works in as its
commission opens, with what an earlier commission of its left unlanded."""

INSPECTION_ROUNDS = 2
"""How often an inspector checks what a task agent changed, at the most. The
task agent is sent back with what was found after every check but the last;
what does not pass the last one is left in the worktree for the user to
decide on."""

INSPECTION_BRIEF_MAX_TOKENS = 1500
"""Cap on what an inspector the host starts is told was to be done: the
commission as its task agent was handed it."""

INSPECTION_FINDINGS_MAX_TOKENS = 1500
"""Cap on what a task agent is sent back with of what an inspector found."""

TEAM_MAX_WORKING = 6
"""How many task agents a leader started for one commission work at a time
(``start_team``, ``subagent``). Beside ``TASK_AGENT_MAX_CONCURRENT``, which
stands."""

TEAM_START_WAIT_SECONDS = 10.0
"""How long ``start_team`` waits, at most, to learn whether the task agents it
started got their git worktrees before it answers the leader. One still being
started by then is told of as started."""

TEAM_PART_BRIEF_MAX_TOKENS = 1500
"""Cap on the brief of one part a leader hands to a team."""

TEAM_ASK_MEMBERS_MAX_TOKENS = 60
"""Cap on what the user is told of one member of a team that is asked about:
its preset and what it takes."""

TEAM_BOARD_SUBJECT_MAX_TOKENS = 60
"""Cap on the title of the entry the host puts on a leader's team board for one
part (its one line, ``nekopower/host/team_board.py``). Every open entry is one
line of the board each member is shown (``TASK_DAG_CONTEXT_MAX_TOKENS``): six
parts at this cap still fit in it. Its description is the part's brief, under
``TEAM_PART_BRIEF_MAX_TOKENS``, read only by whoever asks for it."""

TEAM_STALL_SECONDS = 120.0
"""How long a leader's commission may stand with every task agent it started
over, no run of its own under way and nothing asked of the user, before the
host reminds the leader of it. Once for a commission."""

TEAM_STALL_NOTE_MAX_TOKENS = 300
"""Cap on that reminder."""

PROJECT_MEMBERS_MAX = 12
"""How many members that still take work a project has for one character
before its leader is refused another and told to hand over to one that is
there. As many as the leader is told of (``LEADER_ROSTER_MEMBERS``)."""

# ---------------------------------------------------------------------------
# Task agents
# ---------------------------------------------------------------------------

TASK_AGENT_MAX_CONCURRENT = 10
"""Task agents at work at the same time; further commissions wait in the queue.
The default of the registered limit ``task_agent_max_concurrent``, which
temporary ``limit_bonuses`` can raise by at most 5: kept below
``DSH_SESSION_SLOTS``."""

TASK_AGENT_MAX_TOOL_CALLS_PER_TURN = 100
"""Maximum number of tool calls executed from a single assistant reply.

Calls beyond this limit are skipped without executing and receive error tool
results matching their ``tool_call_id`` so the conversation stays
protocol-valid and the model can continue in smaller batches on the next turn."""

TASK_AGENT_CONTEXT_WINDOW = 200_000
"""Preset context window a task agent's session is managed for, in tokens,
unless the user set another for its model
(``ModelCapabilityStore.set_context_window``). A model whose window is known
to be smaller is given its own: what is used is the smaller of the two."""

TASK_AGENT_COMPACT_AT_TOKENS = 170_000
"""Preset length of a conversation from which it is cut down and summed up,
in a window of ``TASK_AGENT_CONTEXT_WINDOW``. In a window of another size
the point lies at the same part of it (17 in 20), and never so near its end
that the output and a summary have no room. The user may set another for a
model (``ModelCapabilityStore.set_compact_at``)."""

TASK_AGENT_KNOWN_CONTEXT_WINDOWS = {"free-agent-model": 128_000}
"""Windows of models that are known and cannot be learned, by model name.
Used in place of ``TASK_AGENT_CONTEXT_WINDOW`` for a model named here,
unless the user set one for it.

A window is otherwise learned from what a provider says when it refuses a
request as too long. The free tier's agent model refuses none: measured on
2026-11-18, it takes about 131,000 tokens of input and cuts a longer
request off without a word (requests of about 250,000 and of about 500,000
tokens, by its own count, both came back as 131,276 tokens of input, and
were answered). Managed for the preset window, a session with it would be
sent requests of up to ``TASK_AGENT_COMPACT_AT_TOKENS``, and lose part of
every one above 131,000 without anything to tell it. This is the model a
user who configured nothing has."""

TASK_AGENT_CONTEXT_WINDOW_MIN = 4_000
"""The smallest window a session is managed for. A model that takes less
cannot hold a task agent's instructions and tools."""

TASK_AGENT_INFERRED_WINDOW_MIN_TOKENS = 32_000
"""A provider that refuses a request as too long without stating its window
still tells one thing: the window is smaller than that request. The size of
the refused request is taken for the window from then on, when it is at
least this much. Below it nothing is concluded: a refusal of so short a
request is more likely about something else, and a window taken that small
by mistake would be believed for ``MODEL_CONTEXT_WINDOW_REMEMBERED_SECONDS``."""

TASK_AGENT_UNSURE_REFUSAL_TOKENS = 100_000
"""A request of more than this that a provider refuses outright, in words
that are not recognized, is taken for one that was too long: the
conversation is summed up and the request is sent once more. Likewise a
session opened again whose last request failed, with a conversation of more
than this: it is summed up before its first request.

It is the size at which a conversation was summed up while every session
was managed for 128,000 tokens. A model that task agents worked with then
never saw a longer request, so nothing is known of how it answers one;
without this, a session that outlasts a commission would fail every
commission from the first such refusal on, having grown past what its model
takes without anything to say so."""

MODEL_CONTEXT_WINDOW_REMEMBERED_SECONDS = 30 * 24 * 3600
"""How long a model's window, learned from what its provider said when a
request was too long, is believed. After that the setting counts again: if
the model still takes less, one request is refused, the conversation is
summed up, and the window is written down anew."""

TASK_AGENT_BRIEF_MAX_TOKENS = 2400
"""Cap on what the host says of one commission in the message that opens it
(what was dispatched, what the user said, how the user wants such things
done), and likewise on its own part of a task agent's system prompt. What
the task agent space adds to the system prompt and the entries picked for a
commission have caps of their own (``SPACE_BRIEF_MAX_TOKENS``,
``GATEWAY_TOOL_LIST_MAX_TOKENS``)."""

TASK_AGENT_SESSION_NAME_MAX_TOKENS = 16
"""Cap on the name a session is given from the title of its first commission."""

# -- presets, templates and the card of a session -----------------------------

TASK_AGENT_SESSION_INSTRUCTIONS_MAX_TOKENS = 3600
"""Cap on the host's own part of a session's system prompt: how the gateway is
reached, whom the task agent works for, the presets it may start a task agent
with and what its own preset says of its role. With every part at its cap
(the list of presets ``TASK_AGENT_PRESET_ROSTER_MAX_TOKENS``, a role
``TEMPLATE_BODY_MAX_TOKENS``) that comes to some 3200; the built-in
presets alone make it some 670 for the session of a project. What the task
agent space adds has a cap of its own (``SPACE_BRIEF_MAX_TOKENS``)."""

TASK_AGENT_PRESET_ROSTER_MAX_TOKENS = 2200
"""Cap on the list of presets in a session's system prompt, its opening words
and the names included: whole lines, as many as fit. The descriptions may come
to ``TEMPLATE_DESCRIPTIONS_TOTAL_MAX_TOKENS``; names and the words around
them come on top and are counted here, so with very many templates the last
of them are left out of the list (they can still be named). With this and
a role at its cap the host's part stays within
``TASK_AGENT_SESSION_INSTRUCTIONS_MAX_TOKENS``, so the list never cuts off
what the session is told of its own role, which comes after it."""

TEMPLATE_DESCRIPTION_MAX_TOKENS = 100
"""Cap on the one sentence of a template that says when it is used. A longer
one is an error of the template, not cut: it is what a task agent chooses by."""

TEMPLATE_DESCRIPTIONS_TOTAL_MAX_TOKENS = 1500
"""Cap on those sentences of all templates in effect for one project taken
together (the built-in ones, the user's own, the project's): they are in the
system prompt of every session that may start task agents. The template that
goes past it is an error, in the order built-in, the user's, the project's."""

TEMPLATE_BODY_MAX_TOKENS = 800
"""Cap on the text of a template below its front matter: what a session of
that preset is told of its role, after the host's own part of its system
prompt. A longer one is an error of the template."""

TEMPLATE_LABEL_MAX_TOKENS = 20
"""Cap on the name a template of the user's is shown under."""

TEMPLATE_FILE_MAX_BYTES = 32_000
"""A template file larger than this is not read: its text may be 800 tokens."""

TEMPLATE_FILES_MAX = 40
"""How many template files one directory may hold. Those past it, by name,
are listed as errors and not read."""

TEMPLATE_MAX_REQUESTS_CAP = 500
"""The most model requests a template may allow one run of a session."""

CARD_TITLE_MAX_TOKENS = 16
"""Cap on the title on a session's card (a short name for what it is to the
user; some 12 tokens are asked for)."""

CARD_DUTY_MAX_TOKENS = 60
"""Cap on the line of a session's card that says what kind of work it takes."""

CARD_SUMMARY_MAX_TOKENS = 160
"""Cap on the summary on a session's card: what it has done so far and where
that stands (100 words at most are asked for, some 135 tokens of English)."""

BOARD_DOING_MAX_TOKENS = 60
"""Cap on what a card says its session is doing right now: the title of the
commission in hand, the item of its todo list that is in progress, and the
tool it used last. Put together from the ledger; no model is asked."""

BOARD_DOING_EVENTS = 80
"""How many of the latest events of the commission in hand are read for
that: the last todo list and the last tool call are looked for in these and
no further back."""

BOARD_DOING_PART_MAX_TOKENS = 28
"""Cap on each of its parts (the title, the todo item, the tool and what it
was used on)."""

MILESTONE_MAX_TOKENS = 80
"""Cap on the latest milestone a task agent reported (``report`` with status
``progress``: one or two sentences of its own, while it goes on working), as
the HUD card shows it under what the task agent is doing, and as a line of a
query answer tells it to her."""

BOARD_RECENT_SECONDS = 3 * 24 * 3600.0
"""A session of one commission that belongs to no project is on the board
while a commission is under way in it, and for this long after it was last
in use."""

BOARD_LOOSE_MAX = 30
"""Most such sessions on the board, the ones last in use."""

BOARD_LOOSE_CARDS_MAX = 60
"""Most cards those sessions have on the board taken together, the task
agents they started and their copies counted in: each session first, then
what is shown under it, until the board has this many."""

BOARD_CHILD_RECENT_SECONDS = 600.0
"""The session of a task agent another one started is on the board while
the commission that started it is under way, and for this long after that
one ended."""

BOARD_CHILDREN_MAX = 8
"""Most such sessions shown under one session, the ones last in use."""

BOARD_MEMBERS_MAX = 24
"""Most cards one project has on the board, its own session first."""

BOARD_ARCHIVED_PROJECTS_MAX = 20
"""Most archived projects on the board, the ones archived last."""

BOARD_REVISION_KEPT_SECONDS = 10.0
"""For how long the board is taken to be unchanged while the cheap marks of
a change stand still (the ledger's count of writes, the dates of the project
and template files). What those marks do not show (the model that is
configured, a session getting old) is seen once this is over."""

TEAM_TASKS_MAX_ROWS = 200
"""Most tasks of the list a leader shares with its team that a page is given
(``board.read_team_tasks``), those with the lowest ids; the rest are counted."""

TEAM_TASKS_SUBJECT_MAX_TOKENS = 80
"""Cap on the subject of each of those tasks as a page is given it."""

TEAM_TASKS_DESCRIPTION_MAX_TOKENS = 1600
"""Cap on the description of each of those tasks as a page is given it. Above
``TEAM_PART_BRIEF_MAX_TOKENS``: what the leader told a member of its team when
it started it comes whole."""

TEAM_TASKS_FILE_MAX_BYTES = 4 * 1024 * 1024
"""A shared task list file larger than this is not read for a page: it is shown
as empty."""

SESSION_DRAFT_INPUT_MAX_TOKENS = 2000
"""Cap on everything sent to the model to fill in the form of a new session
(``NekoPowerHost.draft_session``), the instructions included."""

SESSION_DRAFT_TEXT_MAX_TOKENS = 600
"""Cap on what the user wrote of the session to be, within that."""

SESSION_DRAFT_LISTING_MAX_TOKENS = 400
"""Cap on the list of what the folder given holds (names and sizes; no file
is opened), within that."""

SESSION_DRAFT_PRESETS_MAX_TOKENS = 500
"""Cap on the presets the form may name, as that call is told of them (one
line each): the built-in ones are some 130 tokens, and of the user's own as
many more as fit. One that is not told of is not offered."""

SESSION_DRAFT_LISTING_ENTRIES = 60
"""How many entries of that folder are looked at, by name."""

SESSION_DRAFT_OUTPUT_MAX_TOKENS = 500
"""``max_completion_tokens`` of that call. What may be kept of an answer (a
name, the card's title and duty, a project description and
``SESSION_DRAFT_RULES_MAX_TOKENS`` of rules) comes to some 390 with the JSON
around it."""

SESSION_DRAFT_RULES_MAX_TOKENS = 220
"""Cap on the draft of rules for the new session, as it is handed back."""

SESSION_DRAFT_SECONDS = 45.0
"""How long that call may take before it is given up as failed."""

SESSION_DRAFT_MODEL_SLOT = "memory"
"""Which of the user's configured models fills in that form."""

TASK_AGENT_CONTINUED_RESULT_MAX_TOKENS = 500
"""Cap on what a commission is told of the outcome of the one it follows up,
when the session's record of that one was removed since. More than a result
summary is stored with (``TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS``), so one is
told whole."""

REPO_DOCUMENTS: tuple[tuple[str, str], ...] = (
    ("file", "AGENTS.md"),
    ("file", "CLAUDE.md"),
    ("file", ".claude/CLAUDE.md"),
    ("files", ".agent/rules"),
    ("files", ".cursor/rules"),
    ("file", ".github/copilot-instructions.md"),
    ("count", "docs/adr"),
)
"""What a repository keeps for agents, as a task agent that works in it is
told (``nekopower/host/repo_docs.py``): paths below the repository's root,
in the order they are listed. ``file`` is one file; ``files`` is a
directory whose files are listed one by one; ``count`` is a directory of
which only the number of files is told. Only names and sizes are read."""

REPO_DOCUMENTS_MAX_LINES = 15
"""Most lines of that list; when there are more files, a last line says how
many were left out."""

REPO_DOCUMENTS_MAX_TOKENS = 600
"""Cap on the whole of it, the sentence in front included. It goes with the
message that opens a commission, after what the commission is and the
entries picked for it, each of which has a cap of its own; from then on it
is part of what was said in the session, and paid with every request until
that is summed up. Fifteen lines of ordinary paths are some 330 tokens; the
cap leaves room for long ones."""

REPO_DOCUMENTS_SCAN_SECONDS = 3.0
"""How long a task agent's start waits for that list to be made. Looking at
the names in a few directories takes milliseconds on a disk; a folder on a
network share that does not answer takes for ever, and the commission is
at work by its status meanwhile. Past this it starts without the list."""

REPO_DOCUMENTS_SCANS_AT_ONCE = 4
"""Most looks for that list that may be under way. One that was given up on
goes on in its thread until the folder answers; with so many out, a task
agent starts without the list at once instead of taking another thread."""

SPACE_EVIDENCE_LOOK_SECONDS = 30.0
"""How long tidying waits for the look at the files the entries rest on:
whether a few hundred files exist, which takes well under a second on a
disk, and never ends on a share that does not answer. Past this, what was
found so far is used, the entry the look is at is left out this time, and
the rest of the tidying goes on."""

SPACE_EVIDENCE_BEFORE_SECONDS = 10.0
"""How long a note waits to be told whether the files it names are there,
before its write takes its turn. Nothing is held meanwhile; the task agent
that filed it waits for its answer. Past this, the files were not looked
at: the note is kept without them, and is told so."""

SPACE_EVIDENCE_ASK_SECONDS = 2.0
"""How long a write to the task agent space waits to be told whether files
that are on record with a note are still there. Asked while the write holds
the lock every write of the space takes, so a share that does not answer
would hold them all up. On a disk the answer takes far less than a
millisecond. Past this, nothing is known of those files: they stay on
record, and speak for nothing this time."""

SPACE_EVIDENCE_ASKED_AT_ONCE = 8
"""Most such questions that were given up on and are not answered, each in
a thread of its own until the file system answers it. While one is out,
nothing is asked about the drive or share it is about; with so many out
nothing is asked at all, and nothing is known of any file a note rests on,
until one of them is answered. A share that never answers keeps its one
until the host is started again."""

SPACE_EVIDENCE_LOOKS_AT_ONCE = 4
"""Most looks that were given up on and have not come back. Each is at one
entry, in a thread of its own, until the files of that entry answer; such
an entry is not looked at again meanwhile. With so many out no look is
started, and the entries that rest on files are passed over."""

REPO_DOCUMENT_PATH_MAX_TOKENS = 60
"""Cap on one path of that list as it is written out. A file may be called
anything, and what it is called goes into a task agent's instructions. A
path longer than that is left out of the list and counted among the ones
that are not listed."""

REPO_DOCUMENTS_ROOT_MAX_TOKENS = 120
"""Cap on the path of the repository's root as that list names it. With a
root longer than that there is no list: a path that is cut names another
place."""

REPO_DOCUMENT_DIRECTORY_MAX_FILES = 200
"""Most files of one directory that are taken into that list: its first by
name."""

REPO_DOCUMENT_DIRECTORY_MAX_SCANNED = 5000
"""Most names of one directory that are looked at to find those. Names
only: no file is opened or measured for it."""

REPO_ROOT_SEARCH_MAX_LEVELS = 32
"""How many directories up from the working directory a repository's root
(a ``.git``) is looked for."""

TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS = 400
"""Cap on the result summary stored for a commission."""

TASK_AGENT_EVENT_TEXT_MAX_CHARS = 4000
"""Size of one stored ``text`` or ``tool_update`` event row (display only,
never sent to a model). Longer runs of output are split into several rows."""

JOURNAL_FULL_TEXT_MAX_BYTES = 4 * 1024 * 1024
"""The longest text (UTF-8) of a session's journal that is kept whole in the
session's ``journal/`` directory, beside the preview its row keeps: the
arguments or the result of a call, its output while it runs, a thought.
Longer ones keep the preview only. Display only, never sent to a model."""

JOURNAL_SESSION_MAX_BYTES = 64 * 1024 * 1024
"""How much one session's ``journal/`` directory may hold. Beyond it what
comes keeps its preview only. Removed with the session's transcript."""

TASK_AGENT_CHILD_RESULT_MAX_TOKENS = 3000
"""Cap on a child task agent's result when it is handed back to its parent."""

# -- the excerpt of the main dialogue a new session is handed ---------------

TASK_AGENT_EXCERPT_MAX_TOKENS = 1000
"""Cap on the excerpt of the main dialogue in the message that opens a
commission in a new session: what she and the user said just before, word for
word, from the newest back. It is in that session's conversation from then
on, so every request of the session carries it until the conversation is
summed up. 0 hands no excerpt over."""

TASK_AGENT_EXCERPT_MESSAGE_MAX_TOKENS = 300
"""Cap on one message within that excerpt: a long one (she read something
out, the user pasted a text) does not push the others out."""

TASK_AGENT_EXCERPT_MAX_AGE_SECONDS = 1800.0
"""How old a message may be to be part of an excerpt. What was said longer
ago is not what a sentence dispatched now refers to."""

TASK_AGENT_EXCERPT_KEPT_MESSAGES = 24
"""How many messages of the main dialogue the agent process keeps in memory
for each character to make excerpts from (``nekopower/host/conversation.py``).
More than an excerpt takes: short messages fit by the dozen."""

TASK_AGENT_EXCERPT_KEPT_CHARS = 4000
"""How much of one message is kept there, in characters: a bound on memory,
not on what a model is sent (that is the token cap above)."""

# -- what a commission uses, and how much it may -----------------------------

TASK_AGENT_USAGE_LIMIT_TOKENS = 5_000_000
"""How many tokens the work on one commission may use before the user is
asked whether it is to go on: what every model request sent and got back,
input read from a provider's cache included, the requests of the task agents
it started counted with its own. When that much is used the commission waits
for the user before its next request; allowed, it gets as much again from
there, and is asked again when that is used; refused, the task agent is told
to hand over what it has. A conversation at the length it is summed up from
(``TASK_AGENT_COMPACT_AT_TOKENS``) gets here in about 29 requests. 0 sets no
limit. Not applied in dsh, which makes its requests by itself. The default:
the user can set another number on the page about the runtime
(``nekopower/host/usage_limit.py``), within the two bounds below."""

TASK_AGENT_USAGE_LIMIT_MIN_TOKENS = 500_000
"""The least the user can set the limit above to: less, and a commission of
any length would stop to ask after a handful of requests."""

TASK_AGENT_USAGE_LIMIT_MAX_TOKENS = 50_000_000
"""The most the user can set the limit above to. There is no setting for no
limit at all on the page: a commission that runs away is stopped by this."""

TASK_AGENT_USAGE_WIND_UP_REQUESTS = 4
"""How many model requests a task agent gets to hand over what it has once
the user allowed no more: enough to write it down and report. They are
counted with what the commission used and are not held back for it. When
they are used and nothing was reported, the commission is put down as stuck,
with the reason."""

# -- copying a session -------------------------------------------------------

TASK_AGENT_FORK_SECONDS = 60.0
"""How long the runtime gets to copy a session's record
(``TaskAgentManager.fork_session``): a record is a file of a few megabytes at
the most, and the time is mostly a runtime process coming up."""

TASK_AGENT_FORK_WITHHELD_TOOLS = (
    "write", "edit", "bash", "pwsh", "monitor", "enter_plan_mode", "exit_plan_mode",
    "subagent", "capability_call", "note_lesson",
    "message_session", "schedule_wake", "ask_session", "staff", "plugins",
    "task_create", "task_update",
)
"""The tools a session that is a copy of another is opened without. It has
the working directory of the session it was copied from, which may be at
work there: one working directory is written by one session at a time. A
copy reads, searches and answers. ``capability_call`` is among them: what
it reaches (plugin entries, the keyboard and mouse, the browser) can write
as well, and the gateway refuses a copy's calls besides; ``note_lesson``
writes into the task agents' space, which later commissions go by. Nor does
it write to other sessions or set itself a wake: a copy answers and is done
with, and a wake would keep a commission in it under way. The tools stay in
what the model is told of (as in the session they were copied from, so a
provider's cache of that is used) and answer that they are not available."""

# -- carrying on in a copy of a project's session ------------------------------

TASK_AGENT_FORK_CONTINUE_ENABLED = True
"""Whether a commission of a project whose session is held by another one (at
work, or waiting for the user) is worked on in a copy of that session
(``fork_session``) instead of waiting for it. The copy reads, searches and
answers, as every copy does (``TASK_AGENT_FORK_WITHHELD_TOOLS``); a commission
that needs a change there is handed back to the session itself, with what the
copy found, and waits for it there as it would have. One that rests does not
hold its session, so nothing waits behind it in the first place."""

TASK_AGENT_FORK_CONTINUE_MAX_PER_SESSION = 3
"""How many commissions may be carried on in copies of one session at once,
looked at when a copy is to be made for one: past it, the next waits for the
session itself. Each takes a place among the task agents at work like any
other; one that finds no place free waits too. Not a limit on what is at work
in copies made before: a commission taken up again in its copy (the user
answered it, or said more of one that is done there) is, and counts against
the places of all task agents only."""

TASK_AGENT_FORK_PENDING_QUESTION_MAX_TOKENS = 300
"""How much of the question a project's session waits for the user to answer
the message that opens a copy of it says (``TASK_AGENT_COPY_SESSION_WAITS``)."""

BESIDE_JUDGE_OUTPUT_MAX_TOKENS = 64
"""What the small model may write when it is asked whether a commission goes on
with what a busy member is at (``LexicalDecisionModel.goes_on_with``): one
line of JSON, with room to spare."""

BESIDE_JUDGE_AT_HAND_MAX_TOKENS = 400
"""How much of what the busy member is at the small model is shown
(``LexicalDecisionModel.goes_on_with``): more than that, and it is not asked,
the commission waiting for the member as it would have."""

DECISION_QUESTION_TIMEOUT_SECONDS = 5.0
"""How long a decision question (on a native decision model, or rehosted on a
chat model that returns token probabilities) may take before the small model's
chat prompt is asked instead (``ConfiguredDecisionLLM.decide``): the coarse
screen, the side question, where a commission belongs and the turn check's
second look. Decision calls answered in 0.1-2 s in the evaluation."""

SIDE_QUESTION_OUTPUT_MAX_TOKENS = 64
"""What the small model may write when it is asked whether a commission is a
side question (``LexicalDecisionModel.side_question``): one line of JSON, with
room to spare."""

TASK_AGENT_FORK_CONTINUE_HOT_SECONDS = 300.0
"""A session whose last model request was made this recently has the head of
its requests in a provider's cache, most likely (Anthropic keeps it five
minutes, OpenAI five to ten): a copy reads it from there, whatever its length.
Past that time it is not copied however short it is, and the commission waits
for it (owner decision D19): every request of the copy would send all of it at
full price, where waiting sends it from the cache of the commission at work
before it."""

TASK_AGENT_FORK_CONTINUE_COLD_MAX_TOKENS = 20_000
"""Maximum parent context size (in tokens) allowed for ``subagent(fork=True)``
when the parent's prompt cache is already cold (older than
``TASK_AGENT_FORK_CONTINUE_HOT_SECONDS``). Small cold contexts can still be
forked cheaply; larger cold prefixes are rejected so the caller starts a fresh
subagent instead of paying full cold re-prefill."""

TASK_AGENT_FORK_HAND_BACK_TOOLS = ("write", "edit", "bash", "pwsh", "subagent", "capability_call")
"""The tools whose call in a copy hands the commission back to the session
itself: it needs a file written, a command run, a capability called, or a
task agent started, which a copy does not do. The others the copy is opened
without (writing to the task agents' space, to other sessions, setting a
wake, asking another session) answer that they are not available, and the
commission goes on in the copy."""

TASK_AGENT_FORK_HAND_BACK_REQUESTS = 1
"""How many model requests a copy gets, once it called one of those tools, to
write down what it found for the session itself."""

TASK_AGENT_FORK_FINDINGS_MAX_TOKENS = 1500
"""How much of what the copy wrote down is carried back to the session
itself (as much as one note from another session)."""

TASK_AGENT_FORKED_WORK_MAX_ITEMS = 5
TASK_AGENT_FORKED_WORK_MAX_TOKENS = 600
TASK_AGENT_FORKED_WORK_ASKED_MAX_TOKENS = 80
"""How much of the user's words each commission a copy finished is quoted with,
in what the session itself is told of it (``TASK_AGENT_FORKED_WORK_ITEM``)."""
"""What a session is told of the commissions copies of it finished while
another was at work in it, with the next commission opened in it: at most
this many, the most recent first, within this many tokens."""

# -- summing up a session nothing is at work in -------------------------------

TASK_AGENT_IDLE_COMPACT_ENABLED = True
"""Whether the host sums up the conversation of a session that has been idle
for a while (below), so that the commission that comes next sends a summary
instead of all of it. On since 2026-11-21 (the owner's decision): it is one
more model request each time, and what it saves depends on the provider and
on whether anything comes next; see the design, section 17.2."""

TASK_AGENT_IDLE_COMPACT_AFTER_SECONDS = 24 * 60.0
"""How long after its last commission ended a session is summed up, unless
the user set another time for the model
(``ModelCapabilityStore.set_idle_compact_after``): 24 minutes. Longer than
providers keep the head of a request in their cache: summed up while that is
kept, the next commission would lose what it could have read from the cache
for a tenth of the price."""

TASK_AGENT_IDLE_COMPACT_AFTER_MIN_SECONDS = 60.0
TASK_AGENT_IDLE_COMPACT_AFTER_MAX_SECONDS = 30 * 24 * 3600.0
"""The shortest and the longest time the user may set it to. A shorter time
would sum a session up between two sentences of the same talk."""

TASK_AGENT_IDLE_COMPACT_MIN_TOKENS = 100_000
"""How long a session's conversation has to be, as of its last request, for
it to be summed up while idle. A shorter one costs more to sum up than its
next requests save."""

TASK_AGENT_IDLE_COMPACT_MAX_FAILURES = 3
"""How many summings up of a session in a row may fail to make a whole
summary (the request failed, came back empty or cut off by its length, or
the model went for a tool) before the host stops summing that session up by
itself. Until then a failed one is not tried again at once: the next time is
when another commission has ended in the session. A summary made, while idle
or in the course of a commission, ends the count. Kept in memory: a host
that is started again counts from none."""

TASK_AGENT_IDLE_COMPACT_SECONDS = 300.0
"""How long one such summing up may take, the session being opened for it
included; cut short after that, and when a commission is to be worked on in
the session."""

TASK_AGENT_IDLE_COMPACT_REQUIRE_CACHE = True
"""When True (default), automatic idle pre-compaction only runs for models
where prompt caching has been observed (``cache_read > 0`` or
``cache_write > 0``), unless the user explicitly configured
``idle_compact_after`` for that model. Non-caching endpoints skip idle
pre-compaction to avoid paying full-price input on sessions that may never
resume."""

TASK_AGENT_SUMMARY_IMAGES_WARM_SECONDS = 300.0
"""How long after the session's last reply from its primary model a summary
request still carries the pictures of the conversation (where prompt caching
works for the model): the head of the request is then likely still in the
provider's cache, which most keep for five minutes after the last read, and
leaving the pictures out would make everything after the first one a miss.
Later, or before any reply in this opening, they are left out: read at the
full price, they would only add to the request."""

MODEL_CACHE_TTL_MIN_SECONDS = 180.0
"""Lower floor for learned prompt-cache TTL estimates (3 minutes)."""

MODEL_CACHE_TTL_MAX_SECONDS = 24 * 3600.0
"""Wide safety ceiling for learned prompt-cache TTL estimates (24 hours).
The 24-minute cold-start default is not an upper bound: observed warm cache
hits past 24 minutes extend ``ttl_low`` freely up to this ceiling."""

MODEL_CACHE_TTL_REMEMBERED_SECONDS = 14 * 24 * 3600.0
"""Sliding expiration window for learned prompt-cache TTL bounds so provider
policy changes are re-discovered automatically."""

MODEL_CACHE_TTL_PRECOMPACT_RATIO = 0.85
"""Fraction of an estimated or prior prompt-cache TTL at which warm idle
sidecar pre-compaction is scheduled so the summary call reads warm cache."""

MODEL_CACHE_TTL_ANTHROPIC_5M_SECONDS = 300.0
MODEL_CACHE_TTL_ANTHROPIC_1H_SECONDS = 3600.0
"""Known native Anthropic ephemeral cache TTL priors (5m default, 1h when
``ephemeral_1h_input_tokens`` writes have been observed)."""

TASK_AGENT_PRECOMPUTE_COMPACT_RATIO = 0.80
"""During an active run, once measured context reaches this fraction of the
compaction threshold, a background sidecar summary (``precompact.json``) is
precomputed without mutating ``transcript.jsonl`` so crossing the threshold
applies in <0.2s."""

COMPACTION_DISCOVERED_TOOLS_MAX_ITEMS = 8
COMPACTION_DISCOVERED_TOOLS_MAX_TOKENS = 3_000
"""Caps on previously discovered MCP/plugin capabilities and lazy tool groups
re-injected after compaction so models do not forget active tools or waste a
round on ``TOOL_GROUP_NOT_LOADED``."""

PLAN_FILE_MAX_TOKENS = 4_000
"""Maximum token budget for re-injecting `<session_dir>/plan.md` across
compactions and plan approval."""

PLAN_REMINDER_INTERVAL_TURNS = 5
"""How often (in turns) the brief vs full plan-mode reminder rotates while
plan mode is active."""

MONITOR_MAX_PER_SESSION = 3
"""Maximum concurrent streaming ``monitor`` processes allowed in one session."""

MONITOR_BATCH_WINDOW_SECONDS = 0.2
MONITOR_LINE_MAX_CHARS = 500
MONITOR_BATCH_MAX_CHARS = 3_000
MONITOR_TOKEN_BUCKET_BURST = 10
MONITOR_TOKEN_BUCKET_REFILL_SECONDS = 2.0
MONITOR_CONGESTION_STOP_SECONDS = 30.0
MONITOR_DEFAULT_TIMEOUT_MS = 300_000
MONITOR_MAX_TIMEOUT_MS = 3_600_000
"""Rate-limiting, batching, and congestion auto-stop guardrails for the
streaming ``monitor`` tool."""

GOAL_EVALUATOR_MODEL_SLOT = "memory"
GOAL_EVALUATOR_INPUT_MAX_TOKENS = 6_000
GOAL_EVALUATOR_OUTPUT_MAX_TOKENS = 256
GOAL_EVALUATOR_TIMEOUT_SECONDS = 20.0
GOAL_EVALUATOR_MAX_REJECTIONS = 3
"""Hard input/output/timeout/rejection bounds for the independent zero-tool
Goal Stop LLM evaluator (uses the ``memory`` tier, fail-open on timeout or
unavailability)."""

GOAL_NO_PROGRESS_ROUNDS = 3
"""Consecutive goal continuation rounds without tool progress before the
runtime automatically marks the goal blocked."""

GOAL_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (60.0, 300.0, 900.0)
"""Backoff intervals (with 0-20% jitter) for retrying transient API failures
on an armed goal before disarming."""

ASK_USER_UNLOAD_AFTER_SECONDS = 600.0
"""How long a ``waiting_user`` commission with no active waking jobs or
monitors may sit idle before its runtime session is unloaded to free slots
and memory; answering later cold-resumes via ``_answer_closed``."""

ASK_OPTION_PREVIEW_MAX_TOKENS = 400
"""Per-option token cap for optional ``preview`` blocks in
``ask_user_question``."""

SUBAGENT_GRACEFUL_WIND_UP_REQUESTS = 2
"""Model turns granted to a subagent when ``interrupt_agent`` is called with
``graceful=true`` before falling back to hard cancellation."""

# -- how long a session of one commission lives --------------------------------

SESSION_SINGLE_LIFETIME_DAYS = 7
"""How long after its last commission ended a session of kind ``single`` (a
commission that belongs to no project, with what followed it up) can still be
gone on with: for this many days. From the day after that it is over: no note
is handed to it, no one asks it anything, it is not woken, a commission of it
that got stuck is not taken up again, and it is not summed up. What was said
in it stays until the old sessions are removed
(``SPACE_TRANSCRIPT_KEPT_SECONDS``) and ``read_session`` reads it. A session
with a commission under way (at work, queued, waiting for the user, resting)
is not over, whatever its age. Sessions of a project do not end this way, nor
do the ones a task agent started for part of its work, or copies
(``Ledger.session_alive``). Counted from when a commission in the session last
changed its status, which is when the last one ended."""

SESSION_ADHOC_MEMBER_LIFETIME_HOURS = 24
"""How long after its last commission ended an ad-hoc project member opened via
the staff ``open`` tool stays active before being shelved as idle (freeing its
project member slot in ``PROJECT_MEMBERS_MAX``). Recalled explicitly by the user
(``recall_agent``), it is promoted out of ad-hoc status and uses the standard
member lifetime."""

DEFERRED_COMMISSION_SECONDS = 3600.0
"""How long a deferred plugin result may stay open before the commission fails."""

# -- worktrees a side session works in (``nekopower/host/worktrees.py``) ---------

WORKTREE_GIT_MIN_VERSION = (2, 45, 0)
"""The oldest git a worktree is made with. Landing merges with
``git merge-tree --write-tree --merge-base`` (``--merge-base`` came with 2.40),
and no git the host runs may fetch an object it lacks (GIT_NO_LAZY_FETCH, read
from 2.45 on, April 2024)."""

WORKTREE_UNTRACKED_MAX_BYTES = 20 * 1024 * 1024
"""A file not under version control and larger than this is left out of a
snapshot: not copied into a worktree, and not carried back from one. Hashing
it would make every snapshot slow (data, models, archives lying about), and
leaving it out means a landing never touches it."""

WORKTREE_MIN_FREE_BYTES = 2 * 1024**3
"""A worktree is not made when less than this is free on its disk."""

WORKTREE_FREE_SPACE_FACTOR = 2.0
"""Nor when less than this many times the size of its checkout is free. What
a session then installs or builds in it comes on top of the checkout."""

WORKTREE_GIT_QUERY_SECONDS = 30.0
"""How long git may take to say its version or what one name points to."""

WORKTREE_GIT_WORK_SECONDS = 600.0
"""How long any other git command may take: most go through the whole index
or every file (a snapshot, making or removing a worktree, a merge, writing
the merged changes). Seconds for a repository of a few thousand files; this
is for slow disks, scanners and much larger repositories."""

WORKTREE_GIT_STOP_SECONDS = 5.0
"""How long a git command that ran out of time, or was cancelled, is given to
be gone after it and every process it started were killed. Its lock on the
repository is held meanwhile, so this is short; past it the process is left
behind and the host goes on."""

WORKTREE_PR_TIMEOUT_SECONDS = 120.0
"""How long remote git operations (fetching a remote default branch, pushing a
delivery branch) and pull-request creation (``gh pr create``) may take before
they are timed out."""

WORKTREE_DEPENDENCY_LINK_ENABLED = True
"""Whether a newly created worktree or non-git working copy links ignored
dependency directories (``WORKTREE_DEPENDENCY_DIRS``) from the project
directory so checks and inspectors can run without reinstalling dependencies."""

WORKTREE_DEPENDENCY_DIRS: tuple[str, ...] = (
    "node_modules",
    ".venv",
    "venv",
    ".conda",
    "vendor",
)
"""Directory names treated as installed dependencies eligible to be linked into
a working copy (Windows junctions / POSIX symlinks). In git repositories only
git-ignored directories of these names are linked; tracked directories are left
alone. Mutable build/test caches and secret files are intentionally excluded."""

WORKTREE_DEPENDENCY_LINK_MAX = 64
"""Maximum number of dependency directories linked into a single working copy."""

WORKTREE_COPY_MAX_FILES = 20_000
"""Maximum number of copyable files in a non-git project directory before
copy-based parallel working copies are refused."""

WORKTREE_COPY_MAX_BYTES = 512 * 1024 * 1024
"""Maximum total size of copyable files (excluding linked dependency
directories and files over ``WORKTREE_UNTRACKED_MAX_BYTES``) in a non-git
project directory before copy-based parallel working copies are refused."""

# ---------------------------------------------------------------------------
# Sessions writing to one another, and being woken
# ---------------------------------------------------------------------------

SESSION_MESSAGE_MAX_TOKENS = 1500
"""Cap on one note a task agent writes to another session. A longer one is
refused, not cut: what does not fit is written to a file and its path sent."""

SESSION_MESSAGE_MAX_DEPTH = 2
"""How far notes may carry work away from what the user asked for. A
commission she dispatched is at depth 0 and writes notes of depth 1; a
commission that is filed for a note has that note's depth and writes one
deeper. A note deeper than this is refused: a commission filed for a note
may itself have one filed, and that one writes to nobody."""

SESSION_MESSAGE_TARGET_INTERVAL_SECONDS = 60.0
"""Shortest time between two notes of one session to the same other session."""

SESSION_MESSAGES_PER_HOUR = 20
"""Notes one session may write within an hour, to whomever. The questions it
asks (``SESSION_ASKS_PER_HOUR``) are counted apart and take none of these.
The default of the registered limit ``session_messages_per_hour``, which
temporary ``limit_bonuses`` can raise."""

SESSION_ASKS_PER_HOUR = 10
"""Questions one session may ask other sessions within an hour (``ask_session``),
counted apart from its notes. Each one has a copy of the other session's
conversation answer it, and every request of that copy carries the whole of
that conversation. The default of the registered limit
``session_asks_per_hour``, which temporary ``limit_bonuses`` can raise."""

SESSION_ASK_MAX_REQUESTS = 8
"""Model requests the copy that answers such a question may make; with them
used up its run ends, and the asker is told what came of it. A question is
cut to ``SESSION_MESSAGE_MAX_TOKENS`` like a note. The default of the
registered limit ``session_ask_max_requests``, which temporary
``limit_bonuses`` can raise."""

SESSION_MESSAGE_QUEUE_MAX = 50
"""Notes that may wait to be handed to one session at a time; with that many
waiting, a further one is refused."""

SESSION_MESSAGE_DEDUP_SECONDS = 600.0
"""Within this time the same words from one session to the same other one are
sent once; the second time the sender is told they went out already."""

SESSION_NOTICE_WAIT_SECONDS = 12 * 3600.0
"""How long the sender of a note that asked to be told when it was dealt with
waits for that word. After it, the sender is told it waited in vain."""

SESSION_NOTICE_TEXT_MAX_TOKENS = 300
"""Cap on what the sender of a note is told of how the turn it began ended:
the last words of that turn."""

RELATED_SESSIONS_SHOWN = 2
"""How many sessions a task agent is told of, at the most, with a commission
that was taken as new work while other sessions did work that shares words
with it (``TaskAgentManager._related_said``): the best matches the
orchestrator found and did not attach it to. Each is one line: its name, its
id, the title of the commission it finished last, and its workdir if set."""

RELATED_SESSIONS_MAX_TOKENS = 280
"""Cap on those lines together (the note in front of them not counted); a
name and a title are each cut at ``AGENT_PAST_TITLE_MAX_TOKENS`` and each
line may include a full ``workdir`` path."""

AGENT_PAST_JOBS = 3
"""How many of the commissions a task agent finished last it is told of where it
starts in a conversation that holds nothing of what it did before
(``TaskAgentManager._past_said``): recalled into a new session, or in one whose
record was removed, being old. 0 tells it nothing."""

AGENT_PAST_TITLE_MAX_TOKENS = 24
"""Cap on the title of each of them there."""

AGENT_PAST_RESULT_MAX_TOKENS = 60
"""Cap on how each of them ended, there."""

AGENT_PAST_JOBS_MAX_TOKENS = 160
"""How much of the cap below those commissions may take, the latest first: the
latest is told whole whatever it comes to, and the ones before it while all of
them are within this. The rest of the cap is its card's."""

AGENT_PAST_MAX_TOKENS = 285
"""Cap on all it is told there of itself: its name, its card and those
commissions. Where that is more, the commissions are kept (within what is
theirs, above) and its card is cut, at the end of what it has done so far. The
note they come with is the host's and is not counted in it; with that and the
two marker lines it comes to about 400 tokens at most (measured: about 250 for a name, a
card of ordinary length and three commissions)."""

RESUME_PAGE_ROWS = 30
"""Commissions in a page of what a task agent has done (``NekoPowerHost.resume``)
when the caller does not say how many."""

RESUME_PAGE_MAX_ROWS = 100
"""Most commissions in such a page."""

RESUME_RESULT_MAX_TOKENS = 120
"""Cap on what such a page says of how one commission ended: the beginning of
its result as it is on record."""

LIBRARY_PAGE_ROWS = 50
"""Shelved task agents in a page of the library (``NekoPowerHost.library``) when
the caller does not say how many."""

LIBRARY_PAGE_MAX_ROWS = 200
"""Most shelved task agents in such a page."""

TIMELINE_PAGE_ROWS = 200
"""Entries of the timeline of sessions (``NekoPowerHost.timeline``) in a page
when the caller does not say how many."""

TIMELINE_PAGE_MAX_ROWS = 1000
"""Most entries of the timeline in one page; a caller that asks for more gets
this many."""

TIMELINE_TEXT_MAX_TOKENS = 120
"""Cap on the text of one timeline entry or wait (what was asked, said,
reported, written): enough for a line on a screen, not the whole of it."""

WAITS_MAX_ROWS = 500
"""Most waits ``NekoPowerHost.waits`` gives at once, the longest waiting
first. The task agents at work at one time, with their children, questions
and queues, come to far fewer."""

# -- what a page of the console reads of a session and of the commissions ----

CONSOLE_TRANSCRIPT_PAGE_ENTRIES = 50
"""Entries of a session's record in one page shown to the user
(``NekoPowerHost.transcript``) when the page does not say how many."""

CONSOLE_TRANSCRIPT_PAGE_MAX_ENTRIES = 200
"""Most entries of a record in one page; a page that asks for more gets this
many."""

CONSOLE_TRANSCRIPT_ENTRY_MAX_TOKENS = 1_200
"""Cap on the text of one entry in a page of a record, and on the arguments
of each tool call in it: enough to read what was said, while the result of a
tool that read a large file does not make the page megabytes long. The page
asks for one entry whole when the user opens it."""

CONSOLE_TRANSCRIPT_WHOLE_ENTRY_MAX_TOKENS = 40_000
"""Cap on one entry of a record when the user opens it whole."""

CONSOLE_TRANSCRIPT_WHOLE_ENTRY_MAX_BYTES = 16 * 1024 * 1024
"""The longest line of a record that is read to show one entry whole: a
longer one (pictures, mostly) is said to be too large."""

CONSOLE_TRANSCRIPT_SCAN_MAX_BYTES = 32 * 1024 * 1024
"""How much of a record is read for one page at most. A page that reaches
this ends there and says where to go on."""

CONSOLE_TRANSCRIPT_SEARCH_HITS = 50
"""Most places of a record a search from the console names
(``NekoPowerHost.search_transcript``), the latest first; how many there are
in all is said beside them."""

CONSOLE_TRANSCRIPT_SEARCH_EXCERPT_TOKENS = 80
"""Cap on the line shown of each place a search names."""

CONSOLE_TRANSCRIPT_SEARCH_MAX_BYTES = 64 * 1024 * 1024
"""How much of a record a search from the console reads, from its end: of a
longer record the earliest part is not looked through, and the answer says
so. The same as a task agent may look through (``SESSION_RECORD_MAX_BYTES``)."""

CONSOLE_TIMELINE_BEFORE_COUNT_MAX = 5_000
"""How far back the entries before where a page begins reading the timeline
are counted (``NekoPowerHost.timeline_start``): a page needs to know only
whether reading from the beginning would hold more than it keeps (3000), and
counting stops here rather than going through all there ever was."""

CONSOLE_TIMELINE_SCENE_MAX_ROWS = 500
"""Most sessions told of in how things stood where a page begins reading the
timeline (``NekoPowerHost.timeline_start``): those under way then. The task
agents at work at one time, with what queues behind them, come to far fewer."""

CONSOLE_TIMELINE_RECENT_EVENT_ROWS = 20_000
"""How far back a page that opens begins reading the timeline, in rows of the
events (``NekoPowerHost.timeline_start``). Most rows are steps of a task
agent, which the timeline leaves out: so many rows come to a few hundred
entries or a couple of thousand, read in a few pages."""

CONSOLE_TIMELINE_RECENT_MESSAGE_ROWS = 2_000
"""The same for the messages sessions wrote one another."""

CONSOLE_COMMISSIONS_ROWS = 200
"""Commissions in one listing for the page that shows them
(``NekoPowerHost.commissions``) when the page does not say how many."""

CONSOLE_COMMISSIONS_MAX_ROWS = 1000
"""Most commissions in one listing."""

CONSOLE_COMMISSIONS_QUEUED_MAX: int | None = None
"""Most commissions waiting for their turn the page of the commissions lists
(``NekoPowerHost.commissions``), the newest first, saying that there are more;
None: all of them. All are listed now: nothing files many at once yet. A
number goes here once something does (a batch of work handed out at once).
Those at work and waiting for the user are always all listed: one that waits
is answered from that list."""

CONSOLE_COMMISSIONS_SCAN_ROWS = 20_000
"""How many commissions, the newest first, are looked through for a listing
that keeps to one project: the ledger cannot keep to that by itself, so
they are read and looked at. A listing that reaches this says that there
may be more."""

CONSOLE_COMMISSIONS_DAYS = 7
"""How far back the listing of commissions goes when the page does not say:
those that changed within so many days. Those under way are always listed."""

SESSION_WAKE_BATCH_ROWS = 10
"""How many waiting things (notes, times that came) are handed to a session
in one go. What is left over follows with the next."""

SESSION_LIST_ROWS = 10
"""Sessions on one page of ``list_sessions``."""

SESSION_LIST_ROW_MAX_TOKENS = 140
"""Cap on one row of ``list_sessions``: name, character, project, its preset
and what it takes (``CARD_DUTY_MAX_TOKENS`` of that at most), where it
stands, its latest commission, when it was last in use."""

SESSION_LIST_LOOKED_AT = 300
"""How many sessions, the ones last in use, ``list_sessions`` looks through
for the words it is given."""

SESSION_LIST_COMMISSIONS = 3
"""How many of a session's latest commissions are looked through for those
words, by their titles."""

SESSION_RESULTS_MAX_TOKENS = 3000
"""Cap on what ``read_session`` hands back of a session's results and
reviews; each of them is short already (``TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS``,
``TASK_AGENT_REVIEW_TEXT_MAX_TOKENS``)."""

SESSION_RESULTS_COMMISSIONS = 8
"""How many of a session's latest commissions ``read_session`` tells the
results of."""

SESSION_SEARCH_HITS = 20
"""Places ``read_session`` names for one search of a session's record."""

SESSION_SEARCH_EXCERPT_MAX_TOKENS = 50
"""Cap on the one line shown of each such place."""

SESSION_READ_SEGMENT_MAX_TOKENS = 2000
"""Cap on one stretch of a session's record handed back by ``read_session``.
More is read by asking for the stretch that follows."""

SESSION_READ_ENTRY_MAX_TOKENS = 600
"""Cap on one entry within such a stretch (one message, one tool result): its
beginning and its end are kept, so one long tool result does not take the
whole stretch."""

SESSION_RECORD_MAX_BYTES = 64 * 1024 * 1024
"""A session's record larger than this is not read by ``read_session``; the
task agent is told so and reads the results instead."""

SESSION_RECORD_JOURNAL_SCAN_ENTRIES = 20000
"""How many entries of other sessions' journals (``journal/``), all of them
together, are looked through when a file with a second name (a hard link) is
read, for one of them under that name. Every read of such a file comes by
there (a pnpm project's files have two names), at some 7 ms a thousand entries
on Windows; past this the rest are not looked through: a second name of a
journal's file is made by a shell command, which reads the file as well."""

SESSION_RECORD_ALIAS_SCAN_ENTRIES = 100000
"""How many entries of a directory are looked at, before it is searched, for a
second name (a hard link) of another session's record. Looked for only where
such a record has a second name at all; a directory with more entries than
this is then not searched, as it cannot be told that the record is not in it.
What a version control system keeps of itself (``.git``) is not counted: a
search does not read it."""

WAKE_MIN_DELAY_SECONDS = 120.0
"""Shortest time a task agent may ask to be woken after. A shorter one is
moved to this, and the task agent is told. Kept below the common 5-minute
prompt-cache TTL so short polling checks (e.g. 180-240 s) can stay warm."""

WAKE_LATE_NOTICE_SECONDS = 120.0
"""When a timer wake fires this many seconds or more past its scheduled
``due_at`` (e.g. after app sleep or restart), tell the task agent how late it
arrived so it knows wall-clock time jumped."""

WAKE_MAX_DELAY_SECONDS = 30 * 24 * 3600.0
"""Longest such time."""

WAKE_PENDING_MAX = 10
"""How many times a session may have set for itself and not yet come to."""

WAKE_DAILY_MAX = 300
"""How often within a day a session may be woken at its own asking."""

WAKE_NOTE_MAX_TOKENS = 200
"""Cap on what a task agent notes for itself with a time it sets."""

WAKE_COALESCE_SECONDS = 2.0
"""How long what is due for a session waits for more of the same, so that
several things that come together start one turn, not one each."""

WAKE_COALESCE_MAX_SECONDS = 10.0
"""The longest that waiting gets when more keeps coming."""

WAKE_HELD_RETRY_SECONDS = 300.0
"""After how long something that could not be handed over is tried again:
NekoPower was switched off, or the session's commission waits for the user."""

WAKE_DUE_PAGE_ROWS = 1000
"""How many wake requests that are due are read from the ledger at a time. All
that are due are read, a page after the other."""

WAKES_CLOSE_WAIT_SECONDS = 1.0
"""How long shutting down waits for what is being handed to a session this
moment to be handed over, before it is cut off."""

WAKE_FAILED_RETRY_MAX_SECONDS = 3600.0
"""The longest pause between two tries to hand over something that failed
for a reason of the host's own (it doubles from ``OUTBOX_RETRY_BASE_SECONDS``)."""

WAKE_SLEEP_DETECT_SECONDS = 30.0
"""Wall-clock vs monotonic-clock jump above which ``SessionWakes`` assumes the
machine just resumed from sleep."""

WAKE_SLEEP_RESUME_BUFFER_SECONDS = 60.0
"""Grace period after OS sleep resume before due session wakes fire, giving
network interfaces and proxies time to settle."""

WAKE_CATCHUP_WINDOW_SECONDS = 7 * 24 * 3600.0
"""Lookback horizon for missed self-scheduled timer wakes; older overdue timer
wakes are voided instead of firing stale patrols."""

JOB_INTERACTIVE_STALL_SECONDS = 45.0
"""Silence threshold after which a running background command ending with an
interactive prompt pattern emits a stall warning."""

JOB_EMPTY_POLL_REMIND_THRESHOLD = 3
"""Consecutive empty ``job_output`` polls on an active job before appending an
anti-spin reminder."""

# ---------------------------------------------------------------------------
# Subprocess hardening (``nekopower/runtime/tools/procs.py``)
# ---------------------------------------------------------------------------

TASK_AGENT_ENV_SCRUB_EXACT_NAMES: frozenset[str] = INTERNAL_SENSITIVE_ENV_NAMES
"""Exact environment variable names scrubbed before launching task-agent
subprocesses (``pwsh``, ``bash``, ``monitor``, and ``dsh``). Covers internal
N.E.K.O. control tokens, access keys, dev secrets, and host control tokens such
as ``ANTIGRAVITY_CSRF_TOKEN``."""

TASK_AGENT_ENV_SCRUB_PREFIXES: tuple[str, ...] = INTERNAL_SENSITIVE_ENV_PREFIXES
"""Internal namespace prefixes (case-insensitive) whose variables are scrubbed
when their remaining name contains a sensitive segment from
``TASK_AGENT_ENV_SCRUB_SENSITIVE_TOKENS``. Ordinary user developer variables
outside these prefixes (such as ``OPENAI_API_KEY``) are preserved by default."""

TASK_AGENT_ENV_SCRUB_SENSITIVE_TOKENS: tuple[str, ...] = INTERNAL_SENSITIVE_ENV_TOKENS
"""Underscore-delimited segments (and unambiguous compound suffixes) that mark
an internal variable matching ``TASK_AGENT_ENV_SCRUB_PREFIXES`` as sensitive."""

TASK_AGENT_ENV_PROTECTED_NAMES: frozenset[str] = PROTECTED_USER_ENV_NAMES
"""User runtime and toolchain variables that are never stripped from task-agent
subprocesses (paths, home/profile dirs, temp dirs, proxies, ``VIRTUAL_ENV``),
even if listed in custom or extra scrub rules."""

TASK_AGENT_ENV_PROTECTED_PREFIXES: tuple[str, ...] = PROTECTED_USER_ENV_PREFIXES
"""User toolchain variable prefixes (such as ``CONDA_``) that are never
stripped from task-agent subprocesses."""

TASK_AGENT_ENV_SCRUB_EXTRA_NAMES: frozenset[str] = frozenset(
    name.strip().upper()
    for name in os.getenv("NEKO_TASK_AGENT_ENV_SCRUB_EXTRA", "").split(",")
    if name.strip()
)
"""Optional extra environment variable names to scrub in addition to the
built-in internal rules (configurable via comma-separated
``NEKO_TASK_AGENT_ENV_SCRUB_EXTRA`` or direct override). Empty by default so
ordinary user developer keys (such as ``OPENAI_API_KEY``) stay available unless
explicitly opted in."""

TASK_AGENT_JOB_MAX_ACTIVE_PROCESSES: int = 256
"""Optional generous Win32 Job Object active-process limit applied per
task-agent shell or monitor command tree via ``JOB_OBJECT_LIMIT_ACTIVE_PROCESS``
to contain accidental fork bombs without OS sandboxing. Set to ``0`` to
disable. The job object is never marked ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``
so programs intentionally launched by the command outlive the shell."""

REST_LOOK_RETRY_DELAYS: tuple[float, ...] = (0.2, 1.0)
"""The pauses before the ledger is asked again, after it could not be read,
for what the end of a run means: how its commission stands, whether task
agents it started are still at work, whether it has asked to be woken. Only
once these are used up is the end given up on, or does the commission end
as one that asked for nothing: ended on the first failure, a time it had
set would be dropped with it. Short, since the events of every other
session wait meanwhile."""

TURNS_OWED_CLOSE_WAIT_SECONDS = 1.0
"""How long shutting down gives what turns that are over still owe (word to
the senders of the notes they took, and that those notes were taken) to be
written, where the ledger could not be written when they ended."""

# ---------------------------------------------------------------------------
# Task agent space (design section 12.1; ``nekopower/host/space.py``)
#
# Everything about it that is likely to be tuned is here: what is added to a
# task agent's instructions and how much, whether commissions are reviewed
# and which are skipped, which model does it, how its input is cut, and how
# much one commission may add. The texts are in
# ``config/prompts/prompts_nekopower_space.py``.
# ---------------------------------------------------------------------------

SPACE_BRIEF_GLOBAL_RULES_MAX_TOKENS = 400
"""Cap on the rules for every task agent (``AGENTS.md`` of the space) as they
are appended to a task agent's system prompt. A Chinese character is some
0.6 to 0.75 of a token here: 400 tokens are some 560 characters."""

SPACE_BRIEF_GLOBAL_INDEX_MAX_TOKENS = 500
"""Cap on the index of the space (``MEMORY.md``) in a task agent's system
prompt. New lines go to the top of an index, so what is cut is the oldest."""

SPACE_BRIEF_GLOBAL_LESSONS_MAX_TOKENS = 300
"""Reserved share of the global index budget for global lessons (lines not
pointing at a project or archive) so project pointers cannot crowd them out."""

SPACE_BRIEF_PROJECT_POINTERS_MAX_TOKENS = 200
"""Reserved share of the global index budget for project and archive pointer
lines in ``MEMORY.md``."""

SPACE_BRIEF_PROJECT_RULES_MAX_TOKENS = 400
"""Cap on the rules of the commission's project in a task agent's system prompt."""

SPACE_BRIEF_PROJECT_INDEX_MAX_TOKENS = 500
"""Cap on the index of the commission's project (or matched stray topic) in a
task agent's system prompt."""

SPACE_BRIEF_STRAY_TOPIC_INDEX_MAX_TOKENS = 300
"""Cap on the stray topics summary index shown to unprojected (stray)
commissions inside ``SPACE_BRIEF_MAX_TOKENS`` (topics have no ``AGENTS.md``)."""

SPACE_STRAY_TOPICS_SHOWN = 12
"""Maximum number of recently used stray topics listed in a stray brief."""

SPACE_BRIEF_MAX_TOKENS = 2100
"""Cap on everything the space adds to a task agent's system prompt: the four
parts above (1800 together), their headings, the line each has when it was
cut, and the note in front of them, which says where the files are, how a
note is to be read and what a pending file is (some 195 tokens with an
ordinary path). It is paid with every request of the session. Nothing is
added while the space holds nothing for the commission. With all four parts
at their caps the whole is some 2040 tokens, as measured; the sixty that
are left are for a data root with a long path. A test keeps the whole
within the cap."""

SPACE_ENTRY_TITLE_MAX_TOKENS = 24
SPACE_ENTRY_DESCRIPTION_MAX_TOKENS = 40
"""Caps on an entry's title and on its line in an index."""

SPACE_ENTRY_CONTENT_MAX_TOKENS = 600
"""Cap on what one ``note_lesson`` call adds to an entry."""

SPACE_LESSONS_PER_COMMISSION = 3
"""Most notes one commission may add with ``note_lesson``, the ones of the
task agents it started counted with its own. What a task agent files goes
into an index as it is, and the newest lines of an index are what the next
task agents are shown: without a limit one commission that was led astray by
a page it read could fill that window with its own lines. Three lines are
about two thirds of it."""

SPACE_SAME_TOPIC_SIMILARITY = 0.8
"""Token-set similarity of two titles of the same entry type at or above which
a new entry is taken to be about the topic of an existing one, and is added to
it instead of becoming a file of its own. Raised from 0.6 now that semantic
consolidation merges related phrasings."""

SPACE_SUPERSEDES_PER_COMMISSION = 2
"""Most host-made entries one commission may explicitly supersede or expire via
``note_lesson``."""

SPACE_PREFETCH_MAX_ENTRIES = 3
"""Most active entries outside the brief index window prefetched into an opening message."""

SPACE_PREFETCH_ENTRY_MAX_TOKENS = 250
"""Cap on the preview text of one prefetched overflow entry."""

SPACE_PREFETCH_TOTAL_MAX_TOKENS = 600
"""Cap on all prefetched overflow entries added to one commission opening."""

SPACE_PREFETCH_MIN_SIMILARITY = 0.35
"""Conservative lexical similarity threshold for zero-LLM overflow prefetch."""

SPACE_UPDATES_NOTICE_MAX_TOKENS = 200
"""Cap on the cache-preserving change notice appended to reused session openings.

Counts only the notice text; the data paths it quotes are added whole on top.
"""

COMPACTION_REREAD_MAX_FILES = 5
"""Most recently read files re-read from disk after in-turn compaction."""

COMPACTION_REREAD_FILE_MAX_TOKENS = 1500
"""Cap on one re-read file snippet injected after compaction."""

COMPACTION_REREAD_TOTAL_MAX_TOKENS = 6000
"""Hard ceiling on all re-read file snippets injected after compaction."""

SPACE_EVIDENCE_MAX_PATHS = 5
"""Most files one note may name as its evidence; the rest are not looked at.
An entry several notes added to keeps the newest so many."""

SPACE_EVIDENCE_PATH_MAX_TOKENS = 80
"""A path longer than this is not taken for evidence. A long absolute path
on Windows is some forty tokens."""

SPACE_SEEN_TO_TAKE_EFFECT = 2
"""How many commissions must have filed a note for it to take effect when
nothing else speaks for it: one that is only inferred, or observed with no
file that exists. A commission and the task agents it started are one."""

SPACE_SEEN_BY_KEPT = 16
"""How many of the commissions that filed an entry are remembered, so that
none of them is counted twice. One that filed it before so many others did
could be counted again; the count itself is kept whole."""

SPACE_HELD_MAX_NOTES = 30
"""Most pending entries (notes that are not in effect yet) which are kept for
one project, or for the space as a whole, while they wait to be seen again.
With more, the ones filed longest ago are removed, file and all. They are
not remembered as removed: the same note may be filed again."""

SPACE_HELD_KEPT_SECONDS = 90 * 24 * 3600.0
"""How long a pending entry waits to be filed again before a round of tidying
removes it, counted by the day it was last filed."""

SPACE_UNUSED_ENTRY_EXPIRE_SECONDS = 60 * 24 * 3600.0
"""How long an active non-verified host entry with zero reads stays active in
an actively read layer before background upkeep expires it (zero LLM calls).
Strictly longer than ``SPACE_PROJECT_IDLE_SECONDS`` so idle projects archive
with intact indexes first."""

SPACE_UNUSED_MIN_LAYER_READS = 5
"""Minimum total validated entry reads across a layer before zero-read cold
entries in that layer are eligible for automatic expiry."""

SPACE_REMOVED_MAX_RECORDS = 1000
"""Most entries the user removed that are remembered for one project, or for
the space as a whole, so that the same note is not kept again."""

SPACE_CALL_AUDIT_TTL_SECONDS = 60 * 24 * 3600.0
"""How long a call-audit-backed entry (no file evidence, not verified) stays
active without re-corroboration before upkeep expires it."""

SPACE_RETIRED_TOMBSTONES_MAX = 1000
"""Most explicitly forgotten or superseded entry fingerprints remembered per
layer in ``notes.json`` so call-audit evidence alone cannot auto-revive them."""

SPACE_EVIDENCE_ENTRIES_PER_UPKEEP = 500
"""Most entries one round of tidying looks at for whether the files they
rest on are still there. With more, the next round goes on where this one
stopped."""

SPACE_EVIDENCE_NAMED_MAX_PATHS = 20
"""Most paths that are looked for in the words of an entry a review or an
archive summary made, to find the files it rests on."""

SPACE_PROJECT_NAME_MAX_TOKENS = 12
SPACE_PROJECT_DESCRIPTION_MAX_TOKENS = 40
"""Caps on a project's name and on its one-line description."""

SPACE_PROJECT_MATCH_MIN_CHARS = 3
"""Least length of a project's name (white space removed) for a commission to
be filed under it because the name occurs in what was dispatched. Shorter
names are too likely to occur by chance."""

SPACE_PROJECT_IDLE_SECONDS = 30 * 24 * 3600.0
"""How long after its last commission a project is archived."""

SPACE_TRANSCRIPT_ARCHIVE_AGE_SECONDS = 7 * 24 * 3600.0
"""How long a session stays idle before its raw ``transcript.jsonl`` is
gzip-compressed in place to ``transcript.jsonl.gz`` (between 7 days and the
30-day removal window ``SPACE_TRANSCRIPT_KEPT_SECONDS``). Compressed records
remain readable by ``records.py`` and ``fork.py`` and decompress transparently
if the session is reopened."""

SPACE_TRANSCRIPT_KEPT_SECONDS = 30 * 24 * 3600.0
"""How long after a commission ended what was said in its session
(``transcript.jsonl`` and ``outputs/``) is kept. Its review and the entries
made from it are kept permanently; its working directory has its own
retention setting (``SPACE_WORK_DIR_KEPT_DAYS``)."""

SPACE_WORK_DIR_KEPT_DAYS = 30
"""Default days after a session was last active (and its files last changed)
before its host-owned ``work/`` directory is automatically removed during
background upkeep. Configurable by the user in ``storage.json``."""

SPACE_WORKTREE_KEPT_DAYS = 14
"""Default days after a left-over git worktree (``held``, ``unlanded`` or
``kept``) was last updated (and its files last changed) before it is
automatically removed during background upkeep. Configurable in ``storage.json``."""

STORAGE_RETENTION_MIN_DAYS = 1
STORAGE_RETENTION_MAX_DAYS = 365
"""Bounds for user-configured retention days in ``storage.json``."""

STORAGE_SCAN_BUDGET_SECONDS = 3.0
"""Total wall-clock budget for measuring directory sizes in ``GET /console/storage``."""

STORAGE_ITEM_BUDGET_SECONDS = 0.25
"""Per-directory measurement budget when scanning many work directories or worktrees,
so a single huge folder does not starve the remaining items."""

STORAGE_AUTO_CLEAN_SCAN_SECONDS = 30.0
"""Per-directory freshness scan budget during background upkeep (``reap_work_dirs``
and ``reap_worktrees``). Runs off the request path so large folders such as
``node_modules`` or ``.venv`` can be scanned completely before automatic cleanup."""

STORAGE_MAX_ITEMS = 200
"""Most items returned per cleanable section (worktrees, working directories) in
``GET /console/storage``; additional items are counted in ``more``."""

DISK_LOW_FREE_BYTES = 5 * 1024**3
"""The console says that a disk is low when less than this is free on the one
NekoPower's data is on, or on one a project works on."""

DISK_BLOCK_FREE_BYTES = 3 * 1024**3
"""Nothing new is begun when less than this is free on either
(``nekopower/host/disk_space.py``). Above ``WORKTREE_MIN_FREE_BYTES``, so new
work is held up before it would lose the working copy it is kept apart in."""

DISK_READ_SECONDS = 2.0
"""How long reading the free space of a disk may take (a network drive that
does not answer); past it the disk counts as unreadable and holds nothing up."""

DISK_NOTICE_INTERVAL_SECONDS = 24 * 3600.0
"""While a disk stays full, the user is told on the HUD no more often than this."""

SPACE_UPKEEP_INTERVAL_SECONDS = 6 * 3600.0
"""Least time between two rounds of tidying the space (archiving idle
projects, removing old transcripts, reviewing failed commissions nobody took
up again). A round is started after a commission has ended, never at startup."""

SPACE_ARCHIVES_PER_UPKEEP = 2
"""Most projects one round of tidying archives; each costs one model call."""

SPACE_ARCHIVE_MAX_ATTEMPTS = 3
"""How many times a summary is asked for before an idle project is archived
without one."""

TASK_AGENT_REVIEW_ENABLED = True
"""Whether finished commissions are reviewed at all. With False no review is
written and no entry is made from one, so that model call is never made;
what task agents file themselves is still kept, and idle projects are still
archived."""

TASK_AGENT_REVIEW_MODEL_SLOT = "memory"
"""Which of the user's configured models writes reviews: ``memory`` (the
large memory-upkeep model) or ``recognition`` (the small one)."""

SPACE_ARCHIVE_MODEL_SLOT = "memory"
"""Which of the user's configured models summarises a project that is
archived; as above."""

TASK_AGENT_REVIEW_DELAY_SECONDS = 2.0
"""How long after a commission ended its review is started: the report to her
goes out first, and the last events of the session are in the ledger."""

TASK_AGENT_REVIEW_MIN_TOOL_CALLS = 3
"""A commission whose task agents made fewer tool calls than this (the ones
in ``TASK_AGENT_REVIEW_UNCOUNTED_TOOLS`` not counted) is not reviewed: there
is too little to learn from, and a review costs one model call. The calls of
the task agents it started count with its own."""

TASK_AGENT_REVIEW_UNCOUNTED_TOOLS = ("report", "note_lesson", "todo_write")
"""Tool calls that say nothing about how much work a commission was."""

TASK_AGENT_REVIEW_FAILED_AFTER_SECONDS = 24 * 3600.0
"""How long a failed commission is left alone before it is reviewed. A failed
commission is often taken up again; reviewed at once, the review would miss
how it ended, and every commission is reviewed once at most."""

TASK_AGENT_REVIEW_INPUT_MAX_TOKENS = 7600
"""Cap on everything sent to the model for one review, the instructions
included. (600 of it came with the card of the session, which the review is
shown and writes anew in the same call: some 340 tokens of instructions,
and the card as it stands.)"""

TASK_AGENT_REVIEW_CARD_MAX_TOKENS = 330
"""Cap on the card of the session as the review is shown it: its title,
what it takes, its summary and what its project is about, each within the
cap it is kept with, the words around them, and after a line that is not
the review's to write a few words that say so."""

TASK_AGENT_REVIEW_PROCESS_MAX_TOKENS = 3050
"""Cap on the account of what the task agent did within that input. Of a
longer one the beginning and the end are kept. With every other part at its
own cap the whole still fits in ``TASK_AGENT_REVIEW_INPUT_MAX_TOKENS``, so
nothing is cut off at the end; a test keeps it so. It is what gives way
when the review's own instructions grow.

It is what is left of the input when what she dispatched may be 600 tokens
and what the user said 800 (``DISPATCH_TEXT_MAX_TOKENS``,
``DISPATCH_USER_TEXT_MAX_TOKENS``)."""

TASK_AGENT_REVIEW_PROCESS_LINE_MAX_TOKENS = 100
"""Cap on one line of that account (one tool call, or one thing said)."""

TASK_AGENT_REVIEW_INDEX_MAX_TOKENS = 400
"""Cap on each of the two indexes (the space's and the project's) shown to
the review, so it adds to an existing entry instead of repeating it."""

TASK_AGENT_REVIEW_PROJECTS_MAX_TOKENS = 300
"""Cap on the list of projects shown to the review."""

TASK_AGENT_REVIEW_FILED_MAX_TOKENS = 200
"""Cap on the list of what the commission filed itself, shown to the review
so that it does not file the same again."""

TASK_AGENT_REVIEW_OUTPUT_MAX_TOKENS = 1900
"""``max_completion_tokens`` of a review: the review itself, up to
``TASK_AGENT_REVIEW_MAX_ENTRIES`` entries, the project and the card of the
session. What may be kept of an answer (the caps below, and those of a
title, a description, the files an entry rests on, a project and the card)
comes to some 1530 tokens with the JSON around it; a test keeps it within
the cap. The fifth that is left over
is for the provider counting otherwise than this code does, Chinese above
all: an answer cut off inside its JSON is worse than room that is not
used. An answer that is cut off all the same is not thrown away whole: the
review and the entries that are complete are kept."""

TASK_AGENT_REVIEW_TEXT_MAX_TOKENS = 400
"""Cap on the review as it is kept. Its prompt asks for 250 words at most,
which is within it (some 330 tokens of English; 400 tokens are some 560
Chinese characters); a longer one is ended where a sentence ends."""

TASK_AGENT_REVIEW_MAX_ENTRIES = 2
"""Most entries one review may file. Few on purpose: a review is one
commission's view, and every entry is a line later task agents are shown."""

TASK_AGENT_REVIEW_ENTRIES_WHEN_STOPPED = 0
"""Most entries the review of a commission the user stopped may file. A
commission is often stopped because it went wrong, and what it did then is
not what later commissions should learn from; its review is still written."""

TASK_AGENT_REVIEW_ENTRY_CONTENT_MAX_TOKENS = 200
"""Cap on the text of one entry a review files, and of one the summary of a
project files. Their prompts ask for two or three sentences of 120 words at
most: some 160 tokens of English, and 200 tokens are some 280 Chinese
characters. A longer one is ended where a sentence ends, since the entry
stays in the space and is read by later task agents."""

TASK_AGENT_REVIEW_ENTRY_EVIDENCE_MAX_PATHS = 2
"""Most files a review, or the summary of a project, may name as what one of
its entries rests on."""

TASK_AGENT_REVIEW_ENTRY_EVIDENCE_PATH_MAX_TOKENS = 40
"""Cap on one of those paths as the model writes it; a longer one is not
looked at. A path below a working directory is some ten tokens, a full one
some twenty-five."""

TASK_AGENT_REVIEWS_PER_UPKEEP = 3
"""Most late reviews one round of tidying has a model write (failed
commissions nobody took up again, and reviews a shutdown cut off). One whose
commission was taken up again while the model wrote is thrown away and not
counted, though the model was asked: that is rare, and counting it would
keep a commission that is due waiting for the next round."""

TASK_AGENT_REVIEWS_LOOKED_AT_PER_UPKEEP = 20
"""Most commissions one round of tidying looks at for a late review, the
oldest first. One that is too short to review costs no model call and does
not use up ``TASK_AGENT_REVIEWS_PER_UPKEEP``."""

SPACE_ARCHIVE_INPUT_MAX_TOKENS = 5000
"""Cap on everything sent to the model for the summary of a project that is
archived."""

SPACE_ARCHIVE_REVIEWS = 12
"""How many of a project's reviews, the newest, its summary is written from."""

SPACE_ARCHIVE_REVIEW_MAX_TOKENS = 300
"""Cap on each of those reviews within that input."""

SPACE_ARCHIVE_REVIEWS_MAX_TOKENS = 3000
"""Cap on all of them together."""

SPACE_ARCHIVE_INDEX_MAX_TOKENS = 800
"""Cap on the project's index within that input."""

SPACE_ARCHIVE_SUMMARY_MAX_TOKENS = 600
"""Cap on the summary as it is kept. Its prompt asks for 300 words at most."""

SPACE_ARCHIVE_MAX_ENTRIES = 2
"""Most entries the summary of a project may file for every project."""

SPACE_ARCHIVE_OUTPUT_MAX_TOKENS = 1800
"""``max_completion_tokens`` of that summary. What may be kept of an answer
(the summary, its line for the index, and ``SPACE_ARCHIVE_MAX_ENTRIES``
entries with the caps a review's entries have) comes to some 1400 tokens
with the JSON around it; a test keeps it within the cap. The rest is for
the provider counting otherwise than this code does; see
``TASK_AGENT_REVIEW_OUTPUT_MAX_TOKENS``."""

SPACE_CONSOLIDATE_ENABLED = True
"""Whether a round of tidying has a model look over the entries of a layer
(the space as a whole, or one project in use) for ones that say the same
thing, have gone out of date, are easily confused, or say "yesterday".
With False that model call is never made; nothing else changes."""

SPACE_CONSOLIDATE_MODEL_SLOT = "memory"
"""Which of the user's configured models does that; see
``TASK_AGENT_REVIEW_MODEL_SLOT``."""

SPACE_CONSOLIDATE_LAYERS_PER_UPKEEP = 2
"""Most layers one round of tidying has looked over; each costs one model
call. A layer is looked over only when an entry of it was added or changed
since it was last looked over, and only when it has
``SPACE_CONSOLIDATE_MIN_ENTRIES`` entries the host made. The layers looked
over longest ago go first; the rest wait for the next round."""

SPACE_CONSOLIDATE_MIN_ENTRIES = 2
"""Least number of entries the host made (in effect or pending) a layer must
have to be looked over: with one there is nothing to compare."""

SPACE_CONSOLIDATE_INPUT_MAX_TOKENS = 7000
"""Cap on everything sent to the model to look over one layer, the
instructions included. The parts below have caps of their own (5150
together); a test keeps the whole within the cap with all at theirs."""

SPACE_CONSOLIDATE_RULES_MAX_TOKENS = 450
"""Cap on authoritative user rules (``AGENTS.md``) shown during consolidation
for rule-conflict reconciliation."""

SPACE_CONSOLIDATE_LIST_MAX_TOKENS = 2200
"""Cap on the list of the layer's entries, one line each (title, description,
how it is known, its state): the entries in effect, the pending ones, and
the ones the user wrote. A line is some 40 tokens, 90 at most."""

SPACE_CONSOLIDATE_TEXTS_MAX_TOKENS = 2500
"""Cap on the full texts within that input: of the entries that are new or
changed since the layer was last looked over, then of the pending ones."""

SPACE_CONSOLIDATE_MAX_PARSE_FAILURES = 2
"""Consecutive unreadable consolidation replies before advancing the layer's
``said`` watermark so one transient formatting glitch retries once on the next
round without looping forever."""

SPACE_REVIEW_TRANSIENT_BACKOFF_SECONDS = 300.0
"""Cooldown applied after a transient 429/5xx/timeout review failure."""

SPACE_REVIEW_TRANSIENT_MAX_ATTEMPTS = 2
"""Maximum attempts for transient review failures before marking a review failed."""

# ---------------------------------------------------------------------------
# Built-in periodic Cron scheduler (host-owned, SQLite persisted)
# ---------------------------------------------------------------------------

CRON_DEFAULT_EXPIRES_SECONDS = 7 * 24 * 3600.0
"""Default lifetime of a recurring Cron job unless renewed or explicitly
marked non-expiring, preventing forgotten jobs from running indefinitely."""

CRON_MAX_JOBS = 50
"""Maximum total number of Cron jobs persisted in the ledger at one time."""

CRON_MAX_JITTER_SECONDS = 30.0
"""Maximum deterministic per-job jitter applied to recurring Cron schedules."""

CRON_SLEEP_DETECT_SECONDS = 30.0
"""Wall-clock vs monotonic-clock jump above which the scheduler assumes the
machine just resumed from sleep."""

CRON_SLEEP_RESUME_BUFFER_SECONDS = 60.0
"""Grace period after OS sleep resume before Cron jobs fire, giving network
and local services time to settle (no hardware wake)."""

CRON_CATCHUP_MAX_RUNS = 1
"""At most one missed occurrence is caught up after offline/sleep downtime;
additional missed ticks are collapsed and skipped to the next future run."""

CRON_POLL_FALLBACK_SECONDS = 60.0
"""Maximum sleep interval of the Cron scheduler loop when waiting for a future
fire time so OS sleep-resume drift is detected promptly."""

CRON_PROMPT_MAX_TOKENS = 500
"""Cap on the instruction prompt stored with a Cron job."""

SPACE_CONSOLIDATE_TEXT_MAX_TOKENS = 400
"""Cap on the text of one entry within those."""

SPACE_CONSOLIDATE_MAX_OPERATIONS = 8
"""Most changes the model may ask for in one layer; more are not made."""

SPACE_CONSOLIDATE_REASON_MAX_TOKENS = 40
"""Cap on why an entry is out of date, as it is kept in the entry."""

SPACE_CONSOLIDATE_MERGED_MAX_TOKENS = 1500
"""Most an entry may say once the texts of another were put into it by
tidying; a merge that would make it longer is not made. Two or three texts
of ``SPACE_ENTRY_CONTENT_MAX_TOKENS``."""

SPACE_CONSOLIDATE_OUTPUT_MAX_TOKENS = 750
"""``max_completion_tokens`` of looking over one layer. What may be kept of an
answer (``SPACE_CONSOLIDATE_MAX_OPERATIONS`` changes of the longest kind)
comes to some 600 tokens with the JSON around it; a test keeps it within
the cap. The rest is for the provider counting otherwise than this code
does; see ``TASK_AGENT_REVIEW_OUTPUT_MAX_TOKENS``. An answer that is cut off
all the same keeps the changes that are complete."""

# ---------------------------------------------------------------------------
# Capability gateway
# ---------------------------------------------------------------------------

GATEWAY_TOOL_LIST_MAX_TOKENS = 3000
"""Budget for the tool definitions one commission is handed up front. Entries
beyond it stay reachable through the gateway's search tool."""

# Explicit device tasks start with the matching tools; set 0 to keep discovery-only routing.
FIRST_TURN_DEVICE_TOOLS = os.getenv("NEKOPOWER_FIRST_TURN_DEVICE_TOOLS", "1").strip().lower() in {"1", "true", "yes", "on"}
# Each group name is also its permission category and group device lease.
BUILTIN_GROUP_KEYBOARD_MOUSE = "keyboard_mouse"
BUILTIN_GROUP_BROWSER = "browser"
BUILTIN_GROUP_HEADLESS_BROWSER = "headless_browser"
BUILTIN_GROUPS: tuple[str, ...] = (
    BUILTIN_GROUP_KEYBOARD_MOUSE,
    BUILTIN_GROUP_BROWSER,
    BUILTIN_GROUP_HEADLESS_BROWSER,
)

GATEWAY_COMMISSION_TOOL_META_KEY = "nekopower/commissionTool"
"""MCP metadata marking tools declared for this commission only."""
# The group of a commission tool, or the groups needed by a fresh user
# instruction in tools/list. Internal MCP metadata, never model input.
GATEWAY_DEVICE_INTENT_META_KEY = "nekopower/deviceIntent"
# Two successful summaries with no intervening ordinary model request or device call.
GATEWAY_IDLE_DEVICE_CYCLE_META_KEY = "nekopower/idleDeviceCycle"

GATEWAY_TOOL_DESCRIPTION_MAX_TOKENS = 200
"""Cap on one tool description served by the gateway."""

GATEWAY_SEARCH_RESULTS = 8
"""Most tools one gateway search returns."""

GATEWAY_RESULT_MAX_TOKENS = 4000
"""Cap on the text of one tool result served by the gateway."""

GATEWAY_COMPACTIONS_META_KEY = "nekopower/compactions"
"""Where a task agent's runtime tells, under a ``tools/call``'s ``_meta``, how
often the session's conversation has been summed up so far. A group of
built-in tools handed over before a summary is not in the conversation after
it: when the number has changed, the gateway hands the group over anew the
next time one of its tools is called. A client that names none is taken to
hold what it was handed."""

GATEWAY_REPLY_META_KEY = "nekopower/reply"
"""Where a task agent's runtime names the model reply a ``tools/call`` was
written in, under the request's ``_meta``: a number that changes with every
reply. A group of built-in tools handed over while the calls of one reply
are carried out is in hand from the next reply on, since the calls after it
in the same reply were written before the group could be read. A client that
names no reply has a group in hand as soon as it is handed over."""

GATEWAY_CALL_ID_META_KEY = "nekopower/toolCall"
"""Where a task agent's runtime names the tool call a ``tools/call`` carries
out, under its ``_meta``: what the call starts goes on record with it. A
client that names none starts it all the same."""

GATEWAY_TOOL_GROUP_MAX_TOKENS = 2000
"""Token budget for loading one built-in tool group through ``capability_search``."""

GATEWAY_MCP_TOOL_SCHEMA_MAX_BYTES = 8 * 1024
"""Maximum serialized JSON byte size for one external MCP tool inputSchema (8 KiB).
Larger schemas are compacted in place before entering a task agent's context."""

GATEWAY_MCP_TOTAL_SCHEMA_MAX_BYTES = 64 * 1024
"""Maximum cumulative serialized JSON byte size for external MCP tool schemas
returned in a single gateway search or namespace browse response (64 KiB)."""

GATEWAY_MCP_NAMESPACE_SUMMARY_MAX_SERVERS = 12
"""Maximum connected external MCP server namespaces summarized inline on
``capability_search`` when external MCP servers are attached."""

GATEWAY_MCP_NAMESPACE_SUMMARY_MAX_TOKENS = 240
"""Token cap for the compact external MCP server namespace summary appended to
``capability_search`` when external MCP servers are connected (zero tokens
when none are connected)."""
"""Cap on what loading one group of built-in tools (keyboard and mouse,
browser) hands a task agent: how the group is used, then the definitions of
its tools. The groups are not listed up front; a task agent loads one when
it needs it and the text then stays in its conversation, so this is what a
group costs a task that uses it. The text is ours
(``config/prompts/prompts_nekopower_builtin.py``); a test keeps every group
inside this cap, so in practice nothing is ever cut. It is kept below the
size at which the runtime prunes old tool results to their head and tail
(``ContextPolicy.prune_threshold_tokens``): a loaded group must not lose its
middle while the task agent still works from it. That holds for a group
handed over with its first call too: it comes as a block of its own in front
of what the call returned, and the runtime takes a result's first block
apart from the rest of its text, both when it caps a result and when it
prunes an old one."""

BUILTIN_OCCUPIED_WAIT_SECONDS = 120.0
"""How long a call of a built-in tool waits for the desktop or the browser
while another commission occupies it (``nekopower/host/leases.py``). After
that the task agent is told who has it and decides how to go on."""

TASK_AGENT_SCREENSHOTS_KEPT = 3
"""How many of the most recent screenshots stay in a task agent's context,
whichever tools they came from (the keyboard-and-mouse tool and the browser's
screenshot tools are counted together); older ones are replaced with a
placeholder. The old keyboard-and-mouse loop sent the current screenshot and
the two before it."""

TASK_AGENT_SCREENSHOTS_EVICT_AT = 7
"""Hysteresis high-water mark for screenshot retention. Once an image pool
reaches this many retained screenshots, the oldest ones are batch-evicted down
to ``TASK_AGENT_SCREENSHOTS_KEPT`` in one step instead of mutating history on
every single turn (which would invalidate prompt KV caches every turn)."""

TEAM_START_STAGGER_SECONDS = 2.5
"""Maximum wait for the first member of a same-preset ``start_team`` group to
emit initial output before launching its remaining peers, avoiding N cold
cache-creation bursts on identical prefixes."""

TASK_AGENT_STREAM_MAX_RETRIES = 3
"""Maximum transient transport/5xx/429 retry attempts for one streamed model
request in the built-in runtime."""

TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS = 0.5
"""Initial exponential backoff delay for transient stream retries."""

TASK_AGENT_STREAM_BACKOFF_MAX_SECONDS = 32.0
"""Maximum backoff delay for transient stream retries."""

TASK_AGENT_STREAM_IDLE_TIMEOUT_SECONDS = 90.0
"""Idle watchdog between consecutive stream chunks before treating a stream as
stalled and entering recovery."""

TASK_AGENT_BATCH_TOOL_RESULT_MAX_TOKENS = 48_000
"""Aggregate token budget for all fresh tool results returned in a single
parallel batch (further bounded by one third of the session context window)."""

TASK_AGENT_AUTO_COMPACT_BREAKER_TURNS = 3
"""Turn span below which repeated automatic compactions count as rapid refill."""

TASK_AGENT_AUTO_COMPACT_BREAKER_COUNT = 3
"""Consecutive rapid auto-compactions before tripping the circuit breaker."""

TASK_AGENT_AUTO_COMPACT_BREAKER_COOLDOWN_TURNS = 6
"""Turns after tripping the auto-compaction breaker before autonomous sessions
automatically reset it even without new human input."""

TASK_AGENT_TODO_NUDGE_TURNS = 10
"""Model turns without updating or being nudged about open todo items before a
gentle reminder is injected."""

TASK_DAG_MAX_TASKS = 200
"""Maximum number of tasks kept on one persistent task DAG board."""

TASK_DAG_CONTEXT_MAX_TOKENS = 600
"""Maximum token budget for re-anchoring open DAG tasks in runtime context or
after context compaction."""

TASK_AGENT_MODEL_SWITCH_PRECOMPACT_RATIO = 0.80
"""When resuming a session on a smaller-window model whose context exceeds this
fraction of the new window, attempt one pre-compaction with the previous model
first so the smaller window does not choke on the existing transcript."""

TASK_AGENT_FALLBACK_MODEL_SLOT = ""
"""Opt-in fallback model slot id or main-app model tier (for example
``"slot_..."``, ``"agent_advanced"``, ``"agent_small"``, or ``"memory"``) used
as a single-hop availability fallback after primary pre-output retries exhaust
on non-billing/non-quota HTTP 429, 529, or 500/502/503/504. Empty (default)
keeps automatic fallback disabled; can also be enabled via
``NEKO_TASK_AGENT_FALLBACK_MODEL_SLOT``."""

MODEL_IMAGE_REFUSAL_REMEMBERED_SECONDS = 7 * 24 * 3600
"""How long "this model takes no pictures", learned from a provider's refusal,
is believed. After that the model is sent pictures again: if it still takes
none, one request is refused and sent once more without them, and it is
written down anew. A model that was misjudged, or has learned to see since,
gets its picture tools back by itself."""

BROWSER_SNAPSHOT_MAX_TOKENS = 3000
"""Cap on one page snapshot handed to a task agent. A longer one is cut and
ends with a line saying so and how to see the rest."""

DESKTOP_UI_TREE_MAX_TOKENS = 1200
"""Cap on one Windows UI Automation control tree returned by ``computer``
action ``ui_tree``. A longer tree is cut by line and says which offset reads
on."""

DESKTOP_SCREENSHOT_UI_TREE_MAX_TOKENS = 600
"""Cap on the compact Windows UI Automation control tree appended to desktop
screenshots and uid-driven actions so the model can act by control uid without
an extra round trip."""

BROWSER_DIALOG_TEXT_MAX_TOKENS = 200
BROWSER_PAGE_URL_MAX_TOKENS = 40
"""Caps on text a page writes that goes into a tool result outside the
snapshot: what a dialog of the page says, and the address of a page in the
list of pages. Longer text is cut and the number of characters left out is
told."""

GATEWAY_CLEARED_CALL_SECONDS = 30.0
"""How long what the gateway ruled on before a call was made (the permission,
the user's agreement to open a browser they closed) waits for that call. The
call follows at once, so this only has to cover a busy moment. When it is up
the ruling is dropped, and an agreement to open the browser with it, whether
or not another call comes by: a call whose turn was stopped never comes, and
one that comes later is ruled on anew."""

GATEWAY_CONFIRMATION_QUESTION_MAX_TOKENS = 200
"""Cap on a plugin's request for confirmation when the gateway puts it to the
user; it reaches the main dialogue model as part of a report."""

# ---------------------------------------------------------------------------
# Shutting down
# ---------------------------------------------------------------------------
# The launcher gives the agent process 8 seconds to stop on its own
# (``graceful_shutdown_timeout`` of the Agent Server in
# ``launcher_core/runtime.py``, the same in merged mode) before it terminates
# it. In that time the process also stops the plugin lifecycle and the embedded
# plugin server, so the host gets a part of it, not all.

HOST_SHUTDOWN_BUDGET_SECONDS = 4.0
"""How long the agent process waits for the host to shut down before it goes
on with the rest of its own shutdown. The host's steps keep running after
that until the process exits; nothing is lost by it, because every status is
already in the ledger and unsent reports go out with the next start."""

AGENT_CONNECTION_DRAIN_SECONDS = 1.0
"""How long the agent server's uvicorn drains open HTTP connections before
running lifespan shutdown hooks (including the browser shutdown timer).
Matches ``MERGED_CONNECTION_DRAIN_TIMEOUT`` so standalone and multiprocess
launches on macOS and Linux reach the browser kill timer well within the
launcher's 8-second graceful shutdown budget."""

BROWSER_KILL_AT_SHUTDOWN_SECONDS = 5.0
"""How long after the agent process began to shut down the browser the
browser tools started is killed, whatever the shutdown has got to by then.
The launcher gives the process 8 seconds and then ends it, without what it
started (``graceful_shutdown_timeout`` in ``launcher_core/runtime.py``). The
steps of the shutdown have bounds of their own (the host's above, the
background tasks', and some have none) that add up to more than that, so the
step that closes the browser is reached late or not at all: this does not
depend on it being reached."""

BROWSER_CLOSE_AT_SHUTDOWN_SECONDS = 4.0
"""How long the browser is given to close by itself once the shutdown gets to
it; less when less than that is left before it is killed (above)."""

KEYS_RETRY_UNTIL_SHUTDOWN_SECONDS = 5.0
"""Until how long after the agent process began to shut down held keys that
the first try after the host stopped could not let go of are tried once more
(after the browser). Bounded by what is left before then, and skipped when
nothing is. The launcher's 8 seconds start before this process's shutdown
does: in merged mode connections are drained first, for up to
``MERGED_CONNECTION_DRAIN_TIMEOUT`` (1 second, ``launcher_core/runtime.py``).
So, scheduling delays aside, this ends about 6 seconds into the launcher's 8.
The last 2 are an estimate, not a guarantee, for what comes after: queueing
the final stats save, waiting for it (bounded only by the save itself;
``report_timeout`` bounds just its report's socket waits, not a busy save
worker or the file lock), and then the last status update, which a slow save
can push past the launcher's end."""

BROWSER_CLOSE_AT_END_ALL_SECONDS = 4.0
"""How long the browser the tools started is given to close when the user
stops every task (``end_all``); killed after that. Asking it to close has
several steps that each have a time of their own and add up to more than the
page waits for an answer to that request (5 seconds)."""

HEADLESS_BROWSER_IDLE_CLOSE_SECONDS = 180.0
"""Close the background headless browser after this many idle seconds so it does
not linger in memory between tasks; the next headless call cold-starts anew."""

SPACE_KEEPER_CLOSE_WAIT_SECONDS = 1.0
"""How long shutting down waits for what the task agent space does in the
background (a review, a round of tidying). A model call is cancelled at
once. Removing the files of an old session runs in a thread, which cannot
be stopped; it takes milliseconds, but a storage that does not answer must
not keep the outbox and the ledger from being closed. Past this time the
thread is left to finish by itself, and the session it works on stays
claimed until it has."""

HOST_CLOSE_STOP_WAIT_SECONDS = 1.5
"""How long closing the task brain waits for stops that are under way.
A stop writes the status first; what is left is one local request to the
plugin server and closing the task agent's session, which take well under a
second. A stop cut off here has still stopped the commission in the ledger,
and the plugin server and the runtime are shut down right afterwards."""

# ---------------------------------------------------------------------------
# Outbox
# ---------------------------------------------------------------------------

OUTBOX_RETRY_BASE_SECONDS = 1.0
OUTBOX_RETRY_MAX_SECONDS = 300.0
"""Reports that could not be delivered are retried after 1 s, 2 s, 4 s ...,
at most every five minutes."""

# ---------------------------------------------------------------------------
# Plugin short descriptions
# ---------------------------------------------------------------------------

PLUGIN_SHORT_DESCRIPTION_INPUT_MAX_TOKENS = 1000
"""Cap on a plugin's description as it is given to the small model that writes
a short description for a plugin whose manifest has none. A manifest's
description is uncapped."""

PLUGIN_SHORT_DESCRIPTION_RETRY_SECONDS = 600.0
"""How long a plugin whose short description could not be written waits before
it is tried again. Without it a model that is not configured, or one that keeps
failing, would be asked again every time the plugins are listed."""

PLUGIN_SHORT_DESCRIPTION_MAX_FAILURES = 3
"""How many times a short description is asked for a plugin and one version of
its description before it is not asked for again, until the description
changes. Failures are kept on disk with the short descriptions, so a restart
neither resets the count nor retries at once."""

PLUGIN_SHORT_DESCRIPTION_FAILURE_RESET_SECONDS = 86400.0
"""After this long since the last failure, a plugin's failures count from zero
again: a model that was not configured, or a network that was down, gets
another try the next day. At most ``PLUGIN_SHORT_DESCRIPTION_MAX_FAILURES``
requests per plugin and description in that time."""

PLUGIN_SHORT_DESCRIPTION_REREAD_SECONDS = 60.0
"""How long a short-descriptions file that exists but could not be read (held
open by another program) is left alone before it is read again."""


# ---------------------------------------------------------------------------
# The dsh runtime (``nekopower/dsh/``)
# ---------------------------------------------------------------------------
# dsh (DeepSeek Harness) is an agent runtime the user may download. It is a
# developer preview whose releases break compatibility, and the permission
# guard (``nekopower/dsh/profile.py``) rests on one of its internal events, so
# exactly one version is used: the one everything here was verified against.

DSH_VERSION = "0.2.1rc2"
"""The release of ``deepseek-harness-runtime-bin`` on PyPI that is downloaded
and driven. Another version found on the disk is not used."""

DSH_PACKAGE = "deepseek-harness-runtime-bin"

DSH_WHEELS: dict[str, dict[str, str | int]] = {
    "win-x64": {
        "file": "deepseek_harness_runtime_bin-0.2.1rc2-py3-none-win_amd64.whl",
        "path": "bc/95/8164c49a5d3430add58db8aeba6546cd05c9ab7ddd2ea3e1acf174448d86",
        "sha256": "d38c18f5117859feedaaa791a0eea37b8644bc187118e7e6f3afa231a5381cb7",
        "size": 83860784,
    },
    "macos-arm64": {
        "file": "deepseek_harness_runtime_bin-0.2.1rc2-py3-none-macosx_14_0_arm64.whl",
        "path": "10/99/723905c63929056e05494e8a659bc8eb9adf671ee6712fb4316930b97ac8",
        "sha256": "96a173abd14141d5328a78791b69729cbfe22fa3e9daf1dc2600d0daa4d6bb28",
        "size": 90016291,
    },
    "macos-x64": {
        "file": "deepseek_harness_runtime_bin-0.2.1rc2-py3-none-macosx_14_0_x86_64.whl",
        "path": "7b/b5/8bd76d1247955ba1f502bd684f9307352a879d703475b547cb6934495b6e",
        "sha256": "80614eee24916ce97d692baf8aed3ba146ed00fc2155d266cb0ede98d9354139",
        "size": 93636346,
    },
    "linux-x64": {
        "file": "deepseek_harness_runtime_bin-0.2.1rc2-py3-none-manylinux_2_28_x86_64.whl",
        "path": "01/f3/1f7b9ea37ece210a5e432089bd63d048b2c45acc910561ec5e730c46a532",
        "sha256": "0a0a4eb85a22cd9339972e6a5ced77a27ec791353a5b220e3e10b8cdbbdeca39",
        "size": 94615763,
    },
    "linux-arm64": {
        "file": "deepseek_harness_runtime_bin-0.2.1rc2-py3-none-manylinux_2_28_aarch64.whl",
        "path": "2e/36/dd6d86ab8e4dd4ec2b3ed09ccb3bb28864d86c4e1c31189f7753bd0c07c6",
        "sha256": "71ed869e3e9a0e3ea398521730889d2d7e154767834165f1553755818e3f2a78",
        "size": 96833408,
    },
}
"""The file of ``DSH_VERSION`` for each platform dsh is released for, by
dsh's own platform tag: its name, where it lies below ``packages/`` on a PyPI
host, its SHA-256 and its size in bytes. The release is not signed; a
download whose SHA-256 differs is deleted and not installed. There is no
build for Windows on ARM."""

DSH_MIN_MACOS = 14
DSH_MIN_GLIBC = (2, 28)
"""The oldest macOS and the oldest C library of a Linux the files above run
on, as their names say (``macosx_14_0``, ``manylinux_2_28``). On an older
system dsh would be installed and then not start, so it counts as a platform
dsh is not released for."""

DSH_DOWNLOAD_HOSTS: tuple[str, ...] = (
    "https://files.pythonhosted.org/packages",
    "https://pypi.tuna.tsinghua.edu.cn/packages",
    "https://mirrors.aliyun.com/pypi/packages",
)
"""Where the file is fetched from, tried in this order: PyPI, then two
mirrors of it that are reachable where PyPI is slow. They serve the same
file; the SHA-256 is checked whichever answered."""

DSH_PNPM_VERSION = "11.29.0"
DSH_PNPM_PACKAGES: dict[str, dict[str, str | int]] = {
    "main": {
        "name": "@pnpm/exe",
        "file": "exe-11.29.0.tgz",
        "sha256": "8adba3afca205162ef1104463a234731b069c44b79ea7f4fbff3c9ffc07b66a5",
        "size": 4995345,
    },
    "win-x64": {
        "name": "@pnpm/win-x64",
        "file": "win-x64-11.29.0.tgz",
        "sha256": "8f02527ca7092c11e03b49a3f1362b3a931dce64b7b2f68407c65fc766db0ddd",
        "size": 39988414,
    },
    "macos-arm64": {
        "name": "@pnpm/macos-arm64",
        "file": "macos-arm64-11.29.0.tgz",
        "sha256": "ba2067d77c0c0089e5b5f40eb2a601ea60d79bbb2fd32bf36773ea33e3f45ddc",
        "size": 45237146,
    },
    "linux-x64": {
        "name": "@pnpm/linux-x64",
        "file": "linux-x64-11.29.0.tgz",
        "sha256": "8e60d808c722593a234de2bbffff8ae27482921f011925f34bb1a7c8ae18a212",
        "size": 48695456,
    },
    "linux-arm64": {
        "name": "@pnpm/linux-arm64",
        "file": "linux-arm64-11.29.0.tgz",
        "sha256": "e72457099714a2b242e9e1dd1ab3a62684f79d93eb0953f67531f02e8abda762",
        "size": 48683686,
    },
}
"""The pnpm that adds plugins to dsh (``nekopower/dsh/plugin_command.py``):
dsh hands ``dsh plugin`` to a ``pnpm`` it looks for on the PATH and brings
none of its own. This one needs no Node.js: ``main`` is its program text, and
each platform's file is the executable that runs it, placed next to it. By
dsh's platform tag, with each file's name on the registry, its SHA-256 and
its size in bytes; a file that differs is deleted and not used. Fetched the
first time a plugin is added, not with dsh. pnpm 11 is not built for macOS on
Intel, which is not supported for dsh plugins."""

DSH_PNPM_REGISTRIES: tuple[str, ...] = (
    "https://registry.npmjs.org",
    "https://registry.npmmirror.com",
)
"""Where pnpm, and then the plugins, are fetched from: the npm registry, then
a mirror of it reachable where it is slow. The first that answers is used."""

DSH_OFFICIAL_PLUGINS: tuple[str, ...] = (
    "@deepseek-ai/dsh-experimental-tool-worktree",
    "@deepseek-ai/dsh-experimental-session-search",
    "@deepseek-ai/dsh-experimental-ralph-bundle",
    "@deepseek-ai/dsh-experimental-terminal-bundle",
    "@deepseek-ai/dsh-experimental-badge-skill-bundle",
    "@deepseek-ai/dsh-experimental-session-titles-bundle",
    "@deepseek-ai/dsh-experimental-voice-input-bundle",
    "@deepseek-ai/dsh-experimental-cot-translation-bundle",
    "@deepseek-ai/dsh-experimental-auto-review",
    "@deepseek-ai/dsh-experimental-inspector-profile",
    "@deepseek-ai/dsh-experimental-plugin-market-bundle",
    "@deepseek-ai/dsh-experimental-agent-team-profile",
    "@deepseek-ai/dsh-experimental-schedule-bundle",
)
"""The optional plugins that are inside dsh's own program: switching one on
fetches nothing. dsh keeps no list of them on the disk; these are the names
``DSH_VERSION`` resolved when each was tried, so they are tried again when
that version changes. That a name is here says only that dsh finds it:
several add nothing to a dsh that serves ACP (pages of dsh's own interface)
or work against the host (``agent-team`` needs the subagent tools the host
switches off)."""

DSH_PLUGIN_SECONDS = 900.0
"""How long adding or removing a dsh plugin may take, fetching pnpm the first
time (some 45 MB) and the look at what dsh loads included. Then it is stopped
and what it had changed is put back. Putting it back
(``DSH_PLUGIN_REPAIR_SECONDS``) and ending dsh afterwards are not part of it."""

DSH_PLUGIN_CHECK_SECONDS = 30.0
"""How long dsh gets to say which of its plugins it loads
(``--dump-config``). It takes a fraction of a second; the first start after
a download reads 270 MB."""

DSH_PLUGIN_REPAIR_SECONDS = 60.0
"""How long pnpm gets to put the plugins back as they were after one was to
be replaced and that failed. Then those that are not are switched off."""

DSH_PLUGIN_LOOK_AGAIN_SECONDS = 60.0
"""How long after dsh gave no answer in time it is asked again, when a page
shows its plugins."""

DSH_PLUGIN_LOCK_SECONDS = 10.0
"""How long the host waits for dsh to let go of the lock of its profile's
``package.json`` before it gives a change of the plugin list up."""

DSH_PLUGIN_LOGS_KEPT = 5
"""How many of the logs dsh writes for each plugin operation are kept; it
never removes one itself."""

DSH_PLUGIN_APPROVAL_SECONDS = 600.0
"""How long after the user allowed a command that adds a dsh plugin the host
carries that command out. It asks for it within a second or two, unless the
commands in front of it on the same line take their time."""

DSH_PLUGIN_OUTPUT_BYTES = 65536
"""How much of the end of what dsh and pnpm wrote is kept of one plugin
operation."""

DSH_DOWNLOAD_CONNECT_SECONDS = 15.0
DSH_DOWNLOAD_READ_SECONDS = 60.0
"""How long one host gets to accept the connection, and to send the next
piece of the file, before the next host is tried."""

DSH_SESSION_SLOTS = 16
"""How many sessions one dsh process can hold at a time. Each takes one of
this many model names the process is configured with, which is how a model
request is told from another session's (``nekopower/dsh/forward.py``). More
than ``TASK_AGENT_MAX_CONCURRENT``: a session that is closing still holds
its name while the next one starts."""

DSH_IDLE_EXIT_SECONDS = 300.0
"""How long every session of a dsh process has to be idle before its sessions
are closed and the process is ended, which gives its memory back (230 MB and
more). A commission taken up again later resumes its dsh session. The same
time the built-in runtime's child process waits."""

DSH_READY_SECONDS = 60.0
"""How long a dsh process gets to answer the first request after it was
started. It answers within a second once its file is in the disk cache; the
first start after a download reads 270 MB."""

DSH_GUARD_READY_SECONDS = 10.0
"""How long after that first answer the permission guard is waited for to say
it was loaded. A process whose guard did not load is ended and not used: its
tools would act without asking."""

DSH_REQUEST_SECONDS = 60.0
"""How long dsh gets to answer a request that does no work of its own:
creating, resuming and closing a session, choosing its model."""

DSH_CLOSE_SECONDS = 15.0
"""How long a dsh process gets to exit after it was told to before it is
killed; closing a session waits this long too."""

DSH_MODEL_RETRIES = 1
"""How often dsh repeats a model request that failed in a way worth
repeating; the built-in runtime's ``ModelConfig.max_retries``."""

DSH_FORWARD_CONNECT_SECONDS = 15.0
"""How long the model endpoint gets to accept a forwarded request. How long
it may take to send the next piece of its answer is the session's
``ModelConfig.request_timeout_seconds``."""

DSH_HOST_TOOL_SECONDS = 50.0
"""How long a call of one of the host's tools may take on dsh. dsh gives a
tool of a service it was handed 60 seconds and then fails the call, with no
way to ask for more; a call that would run into that is answered before it
does, saying that it is still under way."""

DSH_SPILL_KEPT_DAYS = 30
"""How long dsh keeps the full text of a tool result too long for the
context; it removes older ones when it starts."""

DSH_STDERR_LINES_KEPT = 40
"""How many of the last lines dsh wrote to its standard error are kept, for
the reason given when it could not be started."""

DSH_RETRY_SECONDS = 300.0
"""How long after dsh could not be made ready (its process did not come up,
or did not load the permission guard) new commissions go to the built-in
runtime without trying dsh again. A commission that began in dsh is tried
there all the same: only dsh has what was said in it."""

# ---------------------------------------------------------------------------
# Agents of other makers, driven over ACP (``nekopower/acp/``)
# ---------------------------------------------------------------------------

ACP_READY_SECONDS = 60.0
"""How long an agent's process may take to answer ``initialize`` once it was
started. Some start a server of their own first (Codex's adapter starts
Codex), which takes a while on the first start."""

ACP_REQUEST_SECONDS = 60.0
"""How long an agent may take to open, resume or load a session, or to set
its mode: it connects to the tools it is handed meanwhile."""

ACP_CLOSE_SECONDS = 15.0
"""How long an agent may take to close a session, and its process to end
once its input is closed, before it is killed."""

ACP_IDLE_EXIT_SECONDS = 300.0
"""How long an agent's process is kept once all its sessions are idle; it is
ended after that, which closes them (one is taken up again with its next
work, where the agent can)."""

ACP_STDERR_LINES_KEPT = 40
"""How many of the last lines an agent wrote to its standard error are kept,
for the reason given when it could not be started."""

ACP_RETRY_SECONDS = 300.0
"""How long after a kind of agent could not be made ready new commissions
that were not given to it by name go elsewhere without trying it again."""

ACP_TOOL_CALL_SECONDS = 50.0
"""How long a call of one of the host's tools may take before the agent is
answered that it goes on, and is sent its result as a message of its own
once it is done. For a kind whose catalog record gives no number of its own
(``Kind.tool_call_seconds``): agents give such a call up after a minute or
so, and the answer has to be in before."""

ACP_SAID_BEFORE_ERROR_MAX_TOKENS = 200
"""Token budget for what an agent said of a turn that failed, where the error
it answered with says nothing itself: it goes with the reason on record."""

ACP_WORK_LIMIT_SECONDS = 4 * 3600
"""How long one commission may be at work in an agent that does not report
what its model requests used, before the user is asked whether it is to go
on: the time a turn was under way and nobody was being asked anything
(``nekopower/acp/limits.py``). Allowed, it gets as much again from there.
Stands in for ``TASK_AGENT_USAGE_LIMIT_TOKENS``, which cannot be kept there.
An estimate the owner set (2026-12-21), to be looked at once in use. 0 sets
no limit."""

ACP_WORK_LIMIT_MESSAGES = 60
"""How many messages the host may send one commission in such an agent
before the user is asked whether it is to go on; see the limit above. 0 sets
no limit."""

ACP_WORK_LIMIT_SECONDS_BOUNDS = (30 * 60, 40 * 3600)
"""The least and the most the user can set the first of the two limits to."""

ACP_WORK_LIMIT_MESSAGES_BOUNDS = (10, 600)
"""The same of the second."""

PARTNER_NOTE_MAX_TOKENS = 160
"""How much of the line the user wrote of a partner is told to the task
agent that may ask it in (``nekopower/host/partners.py``); the page takes at
most 120 characters."""

ACP_WORK_WIND_UP_SECONDS = 600.0
"""How long a commission the user allowed no more has to hand over what it
has, in the one turn it is given for that, before it is stopped."""

ACP_REFUSED_TURNS_LIMIT = 3
"""After how many turns in a row that an agent ended because something it
asked for was not allowed its commission is put down as stuck, and the user
told so. After each one before that it is told to go on without it
(``ACP_NOT_ALLOWED_GO_ON``). Counted anew from whatever the host sends it."""

# The sessions the user has in other programs (docs/design/nekopower-agency/08-outside-sessions.md).
# How long the list of them is taken as it is, in seconds, before looking at it asks the programs anew.
OUTSIDE_LIST_SECONDS = 600.0
# How many days back it goes, and how many it asks one account of one program for, unless the user asks for more.
OUTSIDE_LIST_DAYS = 30
OUTSIDE_LIST_MAX = 500
# How often one that a page shows is looked at for something new, in seconds.
OUTSIDE_FOLLOW_SECONDS = 5.0
# The most rows of one session that are kept: the latest of a longer one.
OUTSIDE_ROWS_MAX = 20_000
# For how many days what was read of one is kept after it was last looked at.
OUTSIDE_KEPT_DAYS = 30

# ---------------------------------------------------------------------------
# Task-agent media artifacts (inline delivery & image-gen plugin contract)
# ---------------------------------------------------------------------------

TASK_AGENT_MEDIA_ARTIFACT_MAX_BYTES = 10 * 1024 * 1024
"""Maximum size in bytes of a single local image artifact attached to a task
agent report for inline chat delivery."""

TASK_AGENT_MEDIA_ARTIFACT_MAX_COUNT = 4
"""Maximum number of validated image artifacts attached to one task agent
report."""

TASK_AGENT_MEDIA_ARTIFACT_MAX_PIXELS = 16 * 1024 * 1024
"""Maximum pixel area (width * height) accepted per validated image artifact,
guarding against decompression bombs."""

TASK_AGENT_MEDIA_ARTIFACT_MAX_ANIMATION_FRAMES = 300
"""Maximum frame count accepted for animated GIF or WebP artifacts."""

TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS = 5.0
"""Maximum seconds ``_end`` waits for local media artifact collection before
falling back to the text report without blocking event pumping."""

TASK_AGENT_MEDIA_STORE_MAX_BYTES = 64 * 1024 * 1024
"""Total in-memory byte ceiling of the main server's read-only task-agent
media store (``/api/agent/media/{artifact_id}``)."""

TASK_AGENT_MEDIA_STORE_TTL_SECONDS = 3600.0
"""Retention TTL in seconds for each image registered in the task-agent
media store."""

IMAGE_GEN_MAX_REFERENCE_IMAGES = 5
"""Maximum number of reference images allowed by the standard image
generation/editing plugin contract."""

# ---------------------------------------------------------------------------
# Quad-surface presentation: spoken briefs, commission archives & diffs
# ---------------------------------------------------------------------------

TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS = 250
"""Cap on the single spoken brief handed to the main dialogue model for a
task-agent report across all modes (voice and text). Full output is stored in
``commission_archives.full_result`` for the commission detail view."""

TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS = 48
"""Maximum character length of the rule-extracted terminal first-sentence
summary (``outcome_brief``) shown on HUD cards without an LLM call."""

TASK_AGENT_HUD_DOING_THROTTLE_SECONDS = 1.0
"""Minimum interval in seconds between event-driven HUD ``doing`` updates for
one running commission (at most 1 Hz)."""

COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES = 256 * 1024
"""Maximum UTF-8 byte size persisted in ``commission_archives.full_result``;
larger reports are cut on a UTF-8 boundary with ``full_result_truncated=1``."""

COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES = 256 * 1024
"""Maximum UTF-8 byte size persisted in ``commission_archives.plan_copy``;
larger plans are cut on a UTF-8 boundary with ``plan_truncated=1``."""

COMMISSION_DIFF_FILE_MAX_BYTES = 256 * 1024
"""Maximum UTF-8 byte size kept per file patch inside one landed diff
snapshot."""

COMMISSION_DIFF_TOTAL_MAX_BYTES = 2 * 1024 * 1024
"""Maximum total byte size of a landed diff snapshot written under
``<session_dir>/outputs/`` for one commission."""

COMMISSION_DIFF_MAX_FILES = 200
"""Maximum number of changed files recorded inside one landed diff snapshot."""

COMMISSION_EVENTS_DEFAULT_LIMIT = 200
"""Default page size for ``GET /console/commissions/{commission_id}/events``."""

COMMISSION_EVENTS_MAX_LIMIT = 500
"""Upper bound on ``limit`` for ``GET /console/commissions/{commission_id}/events``."""

# ---------------------------------------------------------------------------
# Dialogue / Messenger task-agent sessions (1-per-session silent dialogue)
# ---------------------------------------------------------------------------

DIALOGUE_TURN_MAX_REQUESTS = 3
"""Hard ceiling on model requests per silent dialogue turn (main desktop channel)."""

DIALOGUE_EXTERNAL_TURN_MAX_REQUESTS = 5
"""Hard ceiling on model requests per external IM dialogue turn (covers note/search/governance tools)."""

MESSENGER_DEBOUNCE_SECONDS = 4.0
"""Default group-chat debounce window (seconds) to batch burst messages into one turn."""

MESSENGER_INBOUND_MAX_CHARS = 4_000
"""Maximum character length accepted for a single inbound external message."""

MESSENGER_OUTBOUND_MAX_CHARS = 2_000
"""Maximum character length allowed for a single outbound external message."""

MESSENGER_RATE_LIMIT_PER_MIN = 60
"""Maximum inbound messages accepted per minute per external channel before throttling."""

MESSENGER_OUTBOX_TTL_SECONDS = 24 * 3600
"""Time-to-live (seconds) for undelivered external outbox messages before expiring."""

MESSENGER_OUTBOX_MAX_ATTEMPTS = 6
"""Maximum delivery retries for an outbox message before marking it failed."""

MESSENGER_PAIRING_TTL_SECONDS = 600
"""Lifetime (seconds) of a one-time 6-digit owner pairing code."""

MESSENGER_SEARCH_MAX_DAYS = 30
"""Maximum lookback window (days) for ``search_channel_messages``."""

MESSENGER_SEARCH_MAX_RESULTS = 20
"""Maximum message rows returned by one ``search_channel_messages`` call."""

MESSENGER_SEARCH_MAX_TOKENS = 1_200
"""Hard token ceiling on formatted ``search_channel_messages`` output."""

MESSENGER_PREFILTER_INPUT_MAX_TOKENS = 1_200
"""Hard input token ceiling for non-@ group pre-filter prompts."""

MESSENGER_PREFILTER_OUTPUT_MAX_TOKENS = 64
"""Hard output token ceiling for non-@ group pre-filter replies."""

MESSENGER_PREFILTER_TIMEOUT_SECONDS = 10.0
"""Timeout (seconds) for the small-model non-@ group pre-filter call."""

MESSENGER_RESERVED_TEAM_PLATFORM = "neko_team"
MESSENGER_RESERVED_TEAM_GROUP = "shared"
"""Reserved scoped subject for shared team conventions (writable only by T0/T1)."""

DIALOGUE_TURN_MIN_OUTPUT_TOKENS = 256
DIALOGUE_TURN_DEFAULT_OUTPUT_TOKENS = 300
DIALOGUE_TURN_MAX_OUTPUT_TOKENS = 600
"""Bounds on ``max_output_tokens`` for a single silent dialogue turn."""

DIALOGUE_TURN_MIN_TIMEOUT_SECONDS = 5.0
DIALOGUE_TURN_DEFAULT_TIMEOUT_SECONDS = 25.0
DIALOGUE_TURN_MAX_TIMEOUT_SECONDS = 35.0
"""Bounds on total request/turn timeout for a single silent dialogue turn."""

DIALOGUE_MEMORY_RECALL_MAX_TOKENS = 800
"""Hard token ceiling on formatted memory recall results returned to a messenger task agent."""

DIALOGUE_MEMORY_BUDGET_MS = 800
"""Latency budget in milliseconds passed to memory_server recall endpoints."""

DIALOGUE_RECENT_TASKS_MAX_ITEMS = 8
DIALOGUE_RECENT_TASKS_MAX_TOKENS = 400
"""Caps on read-only recent task summaries returned to a messenger task agent."""

DIALOGUE_SPACE_NOTES_MAX_ITEMS = 6
DIALOGUE_SPACE_NOTES_MAX_TOKENS = 400
"""Caps on read-only task-agent space notes returned to a messenger task agent."""

DIALOGUE_SYSTEM_CONTEXT_MAX_TOKENS = 2_000
DIALOGUE_PROMPT_TEXT_MAX_TOKENS = 4_000
"""Hard input token caps on caller-supplied system context and prompt text for dialogue turns."""

# -- Messenger Phase 2/3 governance, unified limit registry, and shared artifacts --

MESSENGER_EVIDENCE_TTL_SECONDS = 24 * 3600
"""Maximum age (seconds) for an inbound owner ``M<id>`` message to serve as formal governance evidence."""

MESSENGER_APPROVAL_TTL_SECONDS = 24 * 3600
"""Time-to-live (seconds) for pending single-use ``Q<id>`` governance/limit-raise approval requests."""

MESSENGER_APPROVAL_REQUESTS_PER_CHANNEL_HOUR = 6
"""Per-channel hourly cap on newly created external ``Q<id>`` approval requests (anti-spam)."""

MESSENGER_HOST_LIMIT_RAISE_FRACTION = 0.5
"""Share of a budget rule's limit the host asks for when that rule holds an external message back.

When a message is stopped by a budget before the model is called, the host opens one
temporary limit-raise card for the owner: the larger of this share of the rule's limit
and twice the blocked batch's estimated usage, capped by the limit's ``max_bonus``.
"""

MESSENGER_DIALOGUE_EXTERNAL_MAX_REQUESTS_BONUS = 15
"""Hard maximum cumulative bonus above ``DIALOGUE_EXTERNAL_TURN_MAX_REQUESTS`` allowed via ``limit_bonuses``."""

MESSENGER_GOVERNANCE_REAP_INTERVAL_SECONDS = 900.0
"""Host-managed periodic sweep interval (15 minutes) for expired governance rows and shared artifacts."""

MESSENGER_EVIDENCE_EXCERPT_CHARS = 60
"""Fixed prefix length persisted in ``governance_audit`` for evidence traceability (``ref: text[:60]``)."""

MESSENGER_REMOTE_UNLOCK_DEFAULT_HOURS = 4.0
"""Default temporary unlock duration (hours) for an ultra-high-risk category unlocked in Settings."""

MESSENGER_REMOTE_UNLOCK_MAX_HOURS = 168.0
"""Hard ceiling (hours, 7 days) on a single Settings-triggered remote unlock window."""

MESSENGER_CONSOLIDATION_INTERVAL_HOURS = 8.0
"""Default per-channel consolidation interval (hours)."""

MESSENGER_CONSOLIDATION_QUIET_SECONDS = 600.0
"""Quiet tail window (10 minutes) required after the latest message before consolidating a due channel."""

MESSENGER_CONSOLIDATION_MAX_WAIT_SECONDS = 3_600.0
"""Maximum deferral (1 hour) past due time before consolidating an active channel anyway."""

MESSENGER_CONSOLIDATION_INPUT_MAX_TOKENS = 4_000
"""Hard token ceiling on new messages ingested by one per-channel consolidation pass."""

MESSENGER_CONSOLIDATION_OUTPUT_MAX_TOKENS = 500
"""``max_completion_tokens`` ceiling for one per-channel consolidation LLM call."""

MESSENGER_CONSOLIDATION_TIMEOUT_SECONDS = 60.0
"""Timeout (seconds) for one per-channel consolidation LLM call on the ``memory`` tier."""

MESSENGER_OWNER_DM_MEMO_MAX_TOKENS = 200
"""Token cap for the idempotent ``owner-dm-memo:<id>`` entry written to ``recent.json``."""

MESSENGER_OWNER_INBOX_TTL_SECONDS = 24 * 3_600.0
"""Default TTL (24 hours) for ``for_owner`` notes queued in ``owner_inbox_messages``."""

MESSENGER_OWNER_INBOX_MAX_VIEWS = 3
"""Legacy default for the ``owner_inbox_messages.max_views`` column; peeking is read-only, so unacknowledged notes decay by TTL or the 20-item FIFO cap, not by peek count."""

MESSENGER_CHANNEL_EXPERIENCE_MAX_ACTIVE = 40
"""Independent active card cap for ``kind='channel'`` shared experience cards."""

# Cross-session ``message_session`` / ``ask_session`` of messenger dialogue sessions
# run through the same paths as task agents' and share their hourly caps, cooldown
# and depth (``SESSION_MESSAGES_PER_HOUR``, ``SESSION_ASKS_PER_HOUR``,
# ``SESSION_MESSAGE_TARGET_INTERVAL_SECONDS``, ``SESSION_MESSAGE_MAX_DEPTH``); the
# hourly caps can be raised for a while through ``limit_bonuses``.

MESSENGER_MESSAGE_SESSION_MAX_TOKENS = 1_500
"""Hard token ceiling for a single cross-session ``message_session`` or ``ask_session`` payload."""

MESSENGER_ASK_SESSION_DIALOGUE_MAX_REQUESTS = 3
"""Hard ceiling on model requests inside a forked dialogue session answering ``ask_session``."""

MESSENGER_MAIN_SIDE_ANSWER_PER_HOUR = 10
"""Default hourly cap on main-session body-side side-answer calls, counted globally across all requester sessions."""

MESSENGER_OWNER_DM_EXTRACTION_MAX_BATCHES = 3
"""Default maximum Stage-1 extraction batches per owner-DM consolidation pass."""

SHARED_ARTIFACT_MAX_BYTES = 20 * 1024 * 1024
"""Maximum byte size (20 MiB) accepted for a single zero-copy ``F<hash16>`` shared artifact."""

SHARED_ARTIFACT_TEXT_THRESHOLD_BYTES = 20 * 1024
"""Byte size threshold (20 KiB) above which long text payloads are stored as ``F<hash16>`` references."""

SHARED_ARTIFACT_TTL_SECONDS = 7 * 24 * 3600
"""Default retention window (7 days) for unpinned zero-copy shared artifacts."""

SHARED_ARTIFACT_MAX_ARCHIVE_ENTRIES = 512
"""Maximum member entries permitted inside an archive artifact (zip-bomb defense)."""

SHARED_ARTIFACT_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
"""Maximum total uncompressed size (64 MiB) permitted inside an archive artifact (zip-bomb defense)."""

SHARED_ARTIFACT_MAX_ARCHIVE_RATIO = 50.0
"""Maximum uncompressed-to-compressed ratio permitted for archive artifacts (zip-bomb defense)."""

SHARED_ARTIFACT_PROBE_MAX_BYTES = 8 * 1024
"""Maximum bytes read per ``probe`` slice against a shared artifact."""

SHARED_ARTIFACT_PROBE_MAX_TOKENS = 1_200
"""Hard token ceiling on formatted ``probe`` output returned to a model."""



