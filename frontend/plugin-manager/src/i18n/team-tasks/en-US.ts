/**
 * Words of the list a leader shares with its team, and of the split of a team in the list of what
 * happened. Not in the power packs: they are wanted only once the list or the split is opened, and
 * come with those components (`teamTaskWords.ts`). One module per language, all of one shape.
 */
const messages = {
  title: 'Task list',
  whose: '{name}’s team',
  now: 'As it stands now',
  updated: 'updated {time}',
  replaying: 'Replay is at {time}: this is the list as it stands now, not as it stood then',
  close: 'Hide',
  empty: 'Nothing on it yet: the leader and its team have not written to it',
  unreadable: 'The list cannot be read right now',
  more: '{count} more not shown',
  summary: '{count} in all · {doing} in progress · {done} done',
  summaryStuck: '{count} in all · {doing} in progress · {done} done · {stuck} stopped short',
  nobody: 'Not taken yet',
  waitsFor: 'Waits for {ids}',
  ready: 'Ready to start',
  brief: 'Brief',
  briefCut: 'The brief is long: only its beginning is shown',
  statuses: { pending: 'Not started', in_progress: 'In progress', completed: 'Done' },
  states: { landed: 'Merged back', blocked: 'Stuck', failed: 'Failed', stopped: 'Stopped' },
  briefsNow: 'Briefs as the list has them now',
  briefsGone: 'That round is over and the list holds other work now, so no briefs are shown',
  noTask: 'Nothing on the list for it',
  writes: 'changes files',
  only: 'Only this team',
}

export type TeamTaskMessages = typeof messages
export default messages
