/**
 * Something to do is given to another familiar: that one is made, and is given it. Two requests, one after the other, and the window may be
 * loaded anew at any moment of it (its address opened once more, the user reloading it): the one would be here and know of nothing to do.
 * So how far that has come is kept (`handingOver`), each request with its number, and it is gone on with once the window stands again.
 * By its number the host does each of them once, however often it comes, and says what became of it.
 */
import { makeFamiliar, whatBecameOf } from '@/api/console'
import { randomId } from '@/utils/randomId'
import { refused } from './refused'
import type { HandingOver, useAgencyStore } from './store'

type Store = ReturnType<typeof useAgencyStore>

/** Its session. Where no reply came it may be here all the same: the host is asked, for as long as somebody would wait for that. */
async function made(asked: Parameters<typeof makeFamiliar>[0], request: string): Promise<string> {
  try {
    return (await makeFamiliar({ ...asked, request })).session_id
  } catch (failure) {
    const what = refused(failure) ? null : await whatBecameOf(request)
    if (what?.session_id) return what.session_id
    throw failure
  }
}
/**
 * Given it as if the user said it there, and seen through as that is: where no answer came, it stands there as not sent until the host
 * says what became of it. Refused, or not taken as the host says then, it waits in the input, where it is kept. (It may be on record all
 * the same, as stopped or failed.)
 */
async function give(store: Store, session: string, { text, give: request }: HandingOver) {
  await store.say(session, text, 'start', undefined, request)
  const left = store.sent.find((each) => each.session === session && each.state === 'failed')
  if (!left) return
  // (Not where the user had it back, or said it once more meanwhile.)
  const back = () => { if (store.sent.some((each) => each.id === left.id && each.state === 'failed') && !store.sent.some((each) => each.first?.some((at) => at.id === left.id))) store.takeBack(left.id) }
  if (refused(left.failure)) back()
  else void store.whenKnown(left.request).then((later) => { if (later?.state === 'not_taken') back() })
}
/** It is here: from now on all there is to do is to give it that. */
async function goOn(store: Store, mine: HandingOver, session: string) {
  store.handingOver.set(mine.session, { ...mine, made: session })
  if (mine.text) await give(store, session, mine)
  await store.loadSessions()
  // Not what was put there since, by another that could not go on.
  if (store.handing?.session === mine.session) store.handing = null
}

/** `from`: the session it was of. Returns the one of the familiar that has it now; fails where none was made. */
export async function handOver(store: Store, from: string, text: string, asked: Parameters<typeof makeFamiliar>[0]): Promise<string> {
  const mine: HandingOver = { session: from, text, make: randomId(), give: randomId() }
  store.handingOver.set(from, mine)
  try {
    const session = await made(asked, mine.make)
    await goOn(store, mine, session)
    return session
  } finally {
    store.handingOver.delete(from)
  }
}
/**
 * What was under way as the window was loaded anew. Where nobody was made, nobody is: what there is to do is on the page still where one is
 * summoned for it, and it is for the user to press that again.
 */
export function carryOn(store: Store) {
  for (const { cut, ...mine } of [...store.handingOver.values()]) {
    if (!cut) continue
    store.handingOver.set(mine.session, mine)
    const known = mine.made ? Promise.resolve(mine.made) : store.whenKnown(mine.make).then((what) => what?.session_id)
    void known.then((session) => (session ? goOn(store, mine, session) : undefined)).finally(() => store.handingOver.delete(mine.session))
  }
}
