/**
 * How long nothing was heard of a familiar at work. It says no more than that: why, nobody knows here
 * (one that cannot reach its service may try again for minutes without a word of it).
 *
 * Out of what is on record: when its session last changed how it stands (`since`: it began, or was
 * answered), and when each of its entries began and ended. And what was heard since of an entry that is
 * still being written, which is on record only once it is whole.
 */
import type { JournalEntry } from './types'

/**
 * In seconds: from when on it is said that nothing is heard. In the runs on a real computer
 * (2026-12-23 to 25: Codex, Claude Code, OpenCode, small jobs) the longest while without a sign was 24
 * where all went well; the six of more than 60 were all where the service could not be reached (75 to 501).
 */
export const QUIET = 90
/** The same in the midst of a step: a build or a test takes its time. */
export const LONG_STEP = 180

/** `quiet`: nothing is heard of it for that long. `step`: it is at a step for that long, and that is all there is to it. */
export interface Still { kind: 'quiet' | 'step'; minutes: number }

export function stillOf(entries: readonly JournalEntry[], { since, heard = 0, now }: { since: number; heard?: number; now: number }): Still | null {
  // What it was told is not of its doing. The turn is as old as the first word that waited for it.
  const own = entries.filter((entry) => entry.type !== 'turn' && entry.type !== 'brief')
  const last = own.reduce((most, entry) => Math.max(most, entry.at, ((entry.type === 'tool' || entry.type === 'thinking') && entry.ended_at) || 0), Math.max(since, heard))
  const silent = now - last
  // Of several at once the last: it stands right above the line.
  const step = own.filter((entry) => entry.type === 'tool' && entry.state === 'running').pop()
  if (!step) return silent >= QUIET ? { kind: 'quiet', minutes: Math.floor(silent / 60) } : null
  if (silent < LONG_STEP) return null
  // While the user was asked it did not run. Of several questions the last: until when one before it was open is not on record.
  const asked = own.filter((entry) => entry.type === 'ask' && entry.cursor > step.cursor).pop()
  const waited = asked ? Math.max(0, since - asked.at) : 0
  return { kind: 'step', minutes: Math.floor((now - step.at - waited) / 60) }
}
