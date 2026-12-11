/**
 * The line beside the page's title: where things stand among the familiars, said as one would.
 * Who waits for the user comes first, by name; then how many are busy, idle, asleep.
 */
export interface NowCounts {
  /** The names of those that wait for the user, the earliest first. */
  waiting: string[]
  busy: number
  idle: number
  sleeping: number
  /** All there are, waiting or not. */
  total: number
  /** The only one there is: its name and what it is at (or how it stands). */
  only?: { name: string; doing: string } | null
}

type Translate = (key: string, named?: Record<string, unknown>) => string

const K = 'power.colony.status'

export function narrate(n: NowCounts, t: Translate): string {
  if (!n.total) return t(`${K}.none`)
  const rest = [
    n.busy && t(`${K}.busy`, { count: n.busy }),
    n.idle && t(`${K}.idle`, { count: n.idle }),
    n.sleeping && t(`${K}.sleeping`, { count: n.sleeping }),
  ].filter((part): part is string => !!part).join(t(`${K}.sep`))
  if (n.waiting.length) {
    const lead = n.waiting.length === 1
      ? t(`${K}.waitingOne`, { name: n.waiting[0] })
      : t(`${K}.waitingMany`, { name: n.waiting[0], count: n.waiting.length - 1 })
    // Nobody else there (all of them wait): who waits, and nothing more.
    return rest ? t(`${K}.withRest`, { lead, rest }) : lead
  }
  if (n.total === 1 && n.only) return t(`${K}.only`, { name: n.only.name, doing: n.only.doing })
  if (n.sleeping === n.total) return t(`${K}.allAsleep`, { count: n.total })
  return rest
}
