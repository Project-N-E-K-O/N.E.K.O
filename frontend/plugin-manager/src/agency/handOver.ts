/**
 * Something to do is given to another familiar: that one is made, and is given it. Two requests, one after the other, and the window may be
 * loaded anew at any moment of it (its address opened once more, the user reloading it): the one would be here and know of nothing to do.
 * So how far that has come is kept (`handingOver`), each request with its number, and it is gone on with once the window stands again.
 * By its number the host does each of them once, however often it comes, and says what became of it.
 *
 * It is given that as it was when the user pressed it. What they made of it since is theirs to send, and is where they will see it next: on the
 * page where one is summoned for as long as nobody was (`Handing.text` is what stands there), and else in the input of the one that was.
 */
import { effectScope, watch } from 'vue'
import { makeFamiliar } from '@/api/console'
import { randomId } from '@/utils/randomId'
import { refused } from './refused'
import type { HandingOver, useAgencyStore } from './store'

type Store = ReturnType<typeof useAgencyStore>

/** Whether that is on its way, or no answer came to it. Not any more once the host has it or refused it, and once the user had it back or said it once more. */
function isOpen(store: Store, request: string): boolean {
  const mine = store.sent.find((each) => each.request === request && (each.state === 'going' || each.state === 'failed'))
  return mine !== undefined && !store.sent.some((each) => each.first?.some((at) => at.id === mine.id))
}
/**
 * It is here (`session`), and is given that as if the user said it there. Loaded anew, the window sends it once more, but only what is open
 * still (`said`). `given`: it was said there, whatever came back. Seen through as what the user says is: what no
 * answer came to stands there as not sent until the host says what became of it. Refused, or not taken, it waits in the input. (It may be on
 * record all the same, as stopped or failed.)
 */
async function goOn(store: Store, mine: HandingOver, session: string, given = () => {}) {
  const { session: from, text, give: request } = mine
  store.handingOver.set(from, { ...mine, made: session })
  const saying = text && !mine.said ? store.say(session, text, 'start', undefined, request) : null
  let over = () => {}
  const isOver = new Promise<void>((done) => { over = done })
  // (Of no page: whichever it is begun from may be left before that.)
  const watching = effectScope(true)
  watching.run(() => watch(() => isOpen(store, request), (still) => {
    if (still) return
    store.handingOver.set(from, { ...mine, made: session, said: true })
    over()
  }, { flush: 'sync', immediate: true }))
  await saying
  const left = store.sent.find((each) => each.request === request && each.state === 'failed')
  const back = () => {
    if (left && isOpen(store, request)) store.takeBack(left.id)
    over()
  }
  if (left && refused(left.failure)) back()
  else if (left) void store.whenKnown(request).then((later) => (later?.state === 'not_taken' ? back() : over()))
  await store.loadSessions()
  // (Not what was put there since, by another that could not go on.)
  if (store.handing?.session === from) {
    const since = store.handing.text.trim()
    if (since && since !== text) store.sayAgain(session, [since])
    store.handing = null
  }
  given()
  await isOver
  watching.stop()
  store.handingOver.delete(from)
}
/** Whoever is made for it is not known: the host is asked, for as long as it takes. Where nobody was, what there is to do is on the page still where one is summoned for it, and it is for the user to press that again. */
async function carryOnWith(store: Store, mine: HandingOver) {
  const session = mine.made ?? (await store.whenKnown(mine.make))?.session_id
  if (session) await goOn(store, mine, session)
  else store.handingOver.delete(mine.session)
}

/** `from`: the session it was of. Returns the one of the familiar that has it now; fails where none was made, or no answer came: it is gone on with then once the host says that one was. */
export async function handOver(store: Store, from: string, text: string, asked: Parameters<typeof makeFamiliar>[0]): Promise<string> {
  const mine: HandingOver = { session: from, text, make: randomId(), give: randomId() }
  store.handingOver.set(from, mine)
  let session: string
  try {
    session = (await makeFamiliar({ ...asked, request: mine.make })).session_id
  } catch (failure) {
    if (refused(failure)) store.handingOver.delete(from)
    else void carryOnWith(store, mine)
    throw failure
  }
  await new Promise<void>((given) => { void goOn(store, mine, session, given) })
  return session
}
/** What was under way as the window was loaded anew. */
export function carryOn(store: Store) {
  for (const { cut, ...mine } of [...store.handingOver.values()]) {
    if (!cut) continue
    store.handingOver.set(mine.session, mine)
    void carryOnWith(store, mine)
  }
}
