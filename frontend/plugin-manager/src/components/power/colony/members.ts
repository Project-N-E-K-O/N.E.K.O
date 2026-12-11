/**
 * The familiars as the colony's canvas is given them, and what it reads off each: how it stands
 * (for where it stands and whether it moves) and how heavy it is to drag.
 */
import type { BoardAsk } from '@/api/console'
import type { CatLook } from './activity'
import type { Body, Mood } from './canvas/arrange'
import type { BodyKind } from './canvas/feel'

/** One familiar as the colony draws it. */
export interface ColonyMember {
  id: string
  name: string
  avatar: string
  /** The original profession of a shadow, used only for its costume. */
  profession?: string
  /** A newly observed successful delivery; never inferred from returning to idle. */
  successCue?: string
  leader: boolean
  parent: string | null
  look: CatLook
  /** What it said a moment ago; shown above it. */
  said: string
  /** Not there at the moment shown (while what happened is replayed). */
  hidden: boolean
  /** The same for a leader and those it started for the commission it has in hand. */
  team?: string | null
  /** What it asks the user as things stand now, and the commission that asks; not while what happened is replayed. */
  ask?: BoardAsk | null
  commission?: string | null
  /** What it is at, in a few words (from the board). */
  doing?: string
}

/** A project, or the loose commissions, or the messengers: one group on the canvas. */
export interface Territory {
  key: string
  name: string
  loose: boolean
  members: ColonyMember[]
}

const MOODS: Record<CatLook, Mood> = {
  waiting_user: 'waiting', held: 'waiting', unlanded: 'waiting', unborn: 'waiting',
  working: 'busy', compacting: 'busy', queued: 'busy', landing: 'busy', resolving: 'busy',
  idle: 'idle',
  asleep: 'sleeping', resting: 'sleeping',
}

/** How a familiar stands, as far as where it stands and whether it strolls go. */
export const moodOf = (look: CatLook): Mood => MOODS[look] ?? 'idle'

export const bodyOf = (member: ColonyMember): Body => ({ id: member.id, leader: member.leader, parent: member.parent, mood: moodOf(member.look) })

/** How heavy it is to drag (`FEEL.BODY`). */
export function kindOf(member: ColonyMember, land: Territory, count: number): BodyKind {
  if (member.leader && !land.loose && count > 1) return 'lead'
  if (member.avatar === 'shadow') return 'clone'
  if (moodOf(member.look) === 'sleeping') return 'sleepy'
  return 'member'
}
