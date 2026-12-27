/**
 * One thing after another for each session, whoever asks: a drawer that was put away with something still to be kept
 * is through with it before the next one for the same session reads what there is. A failure holds up nobody.
 */
const last = new Map<string, Promise<void>>()
export function inTurn(session: string, does: () => Promise<void>): Promise<void> {
  const mine = (last.get(session) ?? Promise.resolve()).then(does).catch(() => {})
  last.set(session, mine)
  void mine.then(() => { if (last.get(session) === mine) last.delete(session) })
  return mine
}
