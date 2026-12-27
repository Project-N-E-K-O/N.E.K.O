/**
 * Something to do is given to another familiar: that one is made, and is given it. Two requests, one after the other, and the window may be
 * loaded anew at any moment of it (its address opened once more, the user reloading it): the one would be here and know of nothing to do.
 * So how far that has come is kept (`handingOver`), each request with its number, and it is gone on with once the window stands again.
 * By its number the host does each of them once, however often it comes, and says what became of it.
 */
import { watch } from 'vue'
import { makeFamiliar } from '@/api/console'
import { randomId } from '@/utils/randomId'
import { refused } from './refused'
import type { HandingOver, Sent, useAgencyStore } from './store'

type Store = ReturnType<typeof useAgencyStore>

/** Given it as if the user said it there. Refused, it waits in the input, where it is kept. Returns what stands there as not sent, where no answer came. */
async function give(store: Store, session: string, { text, give: request }: HandingOver): Promise<Sent | null> {
  await store.say(session, text, 'start', undefined, request)
  const left = store.sent.find((each) => each.session === session && each.state === 'failed')
  if (!left) return null
  if (!refused(left.failure)) return left
  store.takeBack(left.id)
  return null
}
/** It is here (`session`): all there is to do from now on is to give it that. */
async function goOn(store: Store, mine: HandingOver, session: string): Promise<Sent | null> {
  store.handingOver.set(mine.session, { ...mine, made: session })
  const left = mine.text ? await give(store, session, mine) : null
  await store.loadSessions()
  // Not what was put there since, by another that could not go on.
  if (store.handing?.session === mine.session) store.handing = null
  return left
}
/**
 * Seen through as what the user says is: what no answer came to stands there as not sent until the host says what became of it. Not taken, it
 * waits in the input. (It may be on record all the same, as stopped or failed.) Until then the window sends it once more where it is loaded
 * anew, but not once the user had it back, or said it once more.
 */
function known(store: Store, left: Sent): Promise<void> {
  const stands = () => store.sent.some((each) => each.id === left.id && each.state === 'failed') && !store.sent.some((each) => each.first?.some((at) => at.id === left.id))
  return new Promise<void>((done) => {
    const stop = watch(stands, (still) => { if (!still) done() }, { flush: 'sync' })
    void store.whenKnown(left.request).then((later) => {
      if (later?.state === 'not_taken' && stands()) store.takeBack(left.id)
      stop()
      done()
    })
  })
}
async function end(store: Store, mine: HandingOver, left: Sent | null) {
  if (left) await known(store, left)
  store.handingOver.delete(mine.session)
}
/** Whoever is made for it is not known: the host is asked, for as long as it takes. Where nobody was, what there is to do is on the page still where one is summoned for it, and it is for the user to press that again. */
async function carryOnWith(store: Store, mine: HandingOver) {
  const session = mine.made ?? (await store.whenKnown(mine.make))?.session_id
  await end(store, mine, session ? await goOn(store, mine, session) : null)
}

/** `from`: the session it was of. Returns the one of the familiar that has it now; fails where none was made, or no answer came: it is gone on with then once the host says that one was. */
export async function handOver(store: Store, from: string, text: string, asked: Parameters<typeof makeFamiliar>[0]): Promise<string> {
  const mine: HandingOver = { session: from, text, make: randomId(), give: randomId() }
  store.handingOver.set(from, mine)
  let session: string
  try {
    session = (await makeFamiliar({ ...asked, request: mine.make })).session_id
  } catch (failure) {
    void (refused(failure) ? end(store, mine, null) : carryOnWith(store, mine))
    throw failure
  }
  void end(store, mine, await goOn(store, mine, session))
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
