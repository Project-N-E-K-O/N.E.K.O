/** Looking for what was said and being taken there, keeping one at the top, and being told that something is over: against the stand-in for the host. */
import { expect, test, type Page } from '@playwright/test'
import { createMock } from '../../scripts/agency-mock.mjs'

let mock: ReturnType<typeof createMock>
let origin: string
test.beforeEach(async ({ page }) => {
  mock = createMock({ scene: 'long', pace: 120 })
  origin = `http://127.0.0.1:${await mock.listen(0)}`
  await page.addInitScript(() => {
    localStorage.setItem('locale', 'zh-CN')
    localStorage.setItem('neko-dark-mode', 'false')
  })
})
test.afterEach(async () => { await mock.close() })

const rowOf = (id: string) => mock.state.sessions.find((each) => each.id === id)!
async function open(page: Page, session = 's-xiaodi') {
  await page.goto(`${origin}/ui/agency/s/${session}`)
  await expect(page.locator('.stream__inner.is-drawn')).toBeVisible()
}
async function find(page: Page, words: string) {
  await page.keyboard.press('Control+k')
  await page.locator('.rail__field input').fill(words)
}

test('what was said is found, and leads to where it was said: in the conversation that is shown, and in another', async ({ page }) => {
  await open(page)
  // What is typed takes the place of the name: nothing below moves for it.
  const top = () => page.locator('.rail__rows').evaluate((el) => el.getBoundingClientRect().top)
  const before = await top()
  await page.getByTestId('agency-find').click()
  await expect(page.locator('.rail__field input')).toBeFocused()
  expect(await top()).toBe(before)
  await page.keyboard.press('Escape')
  await expect(page.locator('.rail__field')).toBeHidden()
  const said = page.locator('[data-entry]', { hasText: '第 121 件事' })
  await expect(said).toHaveCount(0)
  await find(page, '第 121 件事')
  const found = page.getByTestId('found')
  await expect(found.locator('mark')).toHaveText(['第', '121', '件事'])
  await found.locator('.found__place').click()
  await expect(said).toBeInViewport()
  // From elsewhere: it is opened there at once, not at its end first.
  // (Of the way back the star is left while something is typed over the name.)
  await page.locator('.rail__star').click()
  await expect(page.getByTestId('agency-home')).toBeVisible()
  await found.locator('.found__place').click()
  await expect(said).toBeInViewport()
  await expect(page.getByTestId('to-latest')).toBeVisible()
  // Down with the keys: from the names to the places, and in.
  await page.locator('.rail__field input').fill('周六')
  // (What was found for the words before stays until something is known of these.)
  await expect(found.locator('[data-found]').first()).toHaveAttribute('data-found', 's-zhencha')
  await page.locator('[data-line]').first().focus()
  await page.keyboard.press('ArrowDown')
  await expect(found.locator('.found__place').first()).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/s-zhencha$/)
  // Nothing of the kind, neither a name nor a word.
  await page.locator('.rail__field input').fill('没有这样的话')
  await expect(page.locator('.rail__said')).toBeVisible()
  await expect(found).toHaveCount(0)
})

test('the place that was asked for last is the one that is gone to, and one that could not be read once it can', async ({ page }) => {
  await open(page)
  const place = (words: string) => page.getByTestId('found').locator('.found__place', { hasText: words })
  const said = (words: string) => page.locator('[data-entry]', { hasText: words })
  // What is far up is read when it is gone to: held back for the first, and refused for the third.
  let let_go = () => {}
  let how: 'hold' | 'refuse' | '' = 'hold'
  await page.route(/\/journal\?.*before=/, async (route) => {
    const now = how
    if (now === 'hold') { how = ''; await new Promise<void>((done) => { let_go = done }) }
    if (now === 'refuse') return route.fulfill({ status: 500, body: '{}' })
    return route.continue()
  })
  await find(page, '第 121 件事')
  await place('第 121 件事').click()
  await page.locator('.rail__field input').fill('第 180 件事')
  await place('第 180 件事').click()
  await expect(said('第 180 件事').first()).toBeInViewport()
  let_go()
  await page.waitForTimeout(700)
  await expect(said('第 180 件事').first()).toBeInViewport()

  how = 'refuse'
  await page.locator('.rail__field input').fill('第 60 件事')
  await place('第 60 件事').click()
  // (Those around it could not be read either.)
  const again = page.locator('.stream__turns > *').filter({ has: said('第 60 件事') }).locator('.turn__failed .textlink')
  await expect(again).toBeInViewport()
  // (With the keys: the space bar presses it, and is not to go down with. Refused until then: read for one beside it, it would be
  // here as well, and there would be nothing left to press.)
  await again.focus()
  how = ''
  await page.keyboard.press('Space')
  // As one that is gone to stands: a third of the way down, and not where its turn begins.
  const there = page.locator('[data-entry]:not([data-entry^="outline:"])', { hasText: '第 60 件事' }).first()
  await expect.poll(() => there.evaluate((el) => {
    const talk = document.querySelector('.stream__scroll')!
    return Math.round((el.getBoundingClientRect().top - talk.getBoundingClientRect().top) / talk.clientHeight * 10)
  })).toBe(3)
})

test.describe('what they do before they are there counts, and not where they asked to be taken before that', () => {
  // (The words themselves: a line of the table of contents, which has them as well, is there before they are read.)
  const said = (page: Page, words: string) => page.locator('[data-entry]:not([data-entry^="outline:"])', { hasText: words }).first()
  const entryOf = (session: string, type: string, commission?: string) =>
    mock.state.journals.get(session)!.find((each) => each.type === type && (!commission || each.commission === commission))!
  /** These places are what is found, whatever is looked for. */
  async function finds(page: Page, ...entries: ReturnType<typeof entryOf>[]) { await findsAs(page, entries) }
  /** `waited`: as it was found it had no turn yet. */
  async function findsAs(page: Page, entries: ReturnType<typeof entryOf>[], waited = false) {
    const found = entries.map((entry, at) => {
      const session = [...mock.state.journals].find(([, list]) => list.includes(entry))![0]
      const { name, preset, avatar, runtime, project, archived } = rowOf(session)
      return { session, total: 1, theirs: null, who: { id: session, name, preset, avatar, runtime, project, archived, outside: false },
        places: [{ commission: entry.commission, entry: entry.id, turn: waited ? null : entry.turn, cursor: entry.cursor, at: 9 - at, what: 'brief', from: 'user', pieces: [{ text: `place ${at}`, found: true }] }] }
    })
    // (Of one session there is one: the places of it are together.)
    const together = found.filter((each, at) => found.findIndex((other) => other.session === each.session) === at)
      .map((each) => ({ ...each, places: found.filter((other) => other.session === each.session).flatMap((other) => other.places) }))
    await page.route('**/journal/search*', (route) => route.fulfill({ json: { success: true, found: together, next: null, whole: true } }))
    await find(page, 'anything')
    await expect(page.locator('.found__place')).toHaveCount(entries.length)
  }
  const place = (page: Page, at: number) => page.locator('.found__place', { hasText: `place ${at}` })
  /** What is asked for from here on waits until it is let go. */
  async function hold(page: Page, what: RegExp) {
    let go = () => {}
    const gone = new Promise<void>((done) => { go = done })
    await page.route(what, async (route) => { await gone; await route.continue() })
    return async () => { go(); await page.waitForTimeout(800) }
  }
  const OLDER = /\/journal\?.*before=/

  test('they went back to the end, scrolled away, or said something', async ({ page }) => {
    await open(page)
    const [first, ...others] = [120, 60, 40, 20, 13].map((at) => entryOf('s-xiaodi', 'brief', `c-l${at}`))
    await finds(page, first!, ...others)
    const last = said(page, '第 200 件办好了')
    await place(page, 0).click()
    await expect(said(page, '第 121 件事')).toBeInViewport()
    let release = await hold(page, OLDER)
    await place(page, 1).click()
    await page.getByTestId('to-latest').click()
    await release()
    await expect(last).toBeInViewport()
    await place(page, 0).click()
    await expect(said(page, '第 121 件事')).toBeInViewport()
    release = await hold(page, OLDER)
    await place(page, 2).click()
    await page.getByTestId('talk').hover()
    const top = () => page.getByTestId('talk').evaluate((el) => el.scrollTop)
    const before = await top()
    await page.mouse.wheel(0, 60)
    await expect.poll(top).toBeGreaterThan(before + 30)
    await release()
    await expect(said(page, '第 121 件事')).toBeInViewport()
    // With a finger as well, which goes down on what was said.
    release = await hold(page, OLDER)
    await place(page, 4).click()
    await page.locator('.turn .brief').first().dispatchEvent('touchmove')
    await release()
    await expect(said(page, '第 121 件事')).toBeInViewport()
    release = await hold(page, OLDER)
    await place(page, 3).click()
    await page.locator('.session__dock textarea').fill('先别管那个')
    await page.locator('.session__dock textarea').press('Enter')
    await release()
    await expect(page.locator('.stream', { hasText: '先别管那个' }).getByText('先别管那个').last()).toBeInViewport()
  })

  test('they left, and are back some time', async ({ page }) => {
    await open(page, 's-zhencha')
    await finds(page, entryOf('s-xiaodi', 'brief', 'c-l60'))
    const release = await hold(page, /s-xiaodi\/journal/)
    await place(page, 0).click()
    await expect(page).toHaveURL(/s-xiaodi$/)
    await page.locator('.rail__star').click()
    await expect(page.getByTestId('agency-home')).toBeVisible()
    await release()
    await page.goBack()
    await expect(said(page, '第 200 件办好了')).toBeInViewport()
    await page.waitForTimeout(800)
    await expect(said(page, '第 200 件办好了')).toBeInViewport()
  })

  test('they asked for another place while one conversation gave way to the other, and that one alone is lit', async ({ page }) => {
    await open(page)
    await finds(page, entryOf('s-xiaodi', 'brief', 'c-l60'), entryOf('s-xiaodi', 'brief', 'c-l61'), entryOf('s-zhencha', 'brief'))
    await page.evaluate(async () => {
      const at = (words: string) => [...document.querySelectorAll<HTMLElement>('.found__place')].find((each) => each.textContent!.includes(words))!
      at('place 2').click()
      await new Promise((done) => setTimeout(done, 30))
      at('place 0').click()
    })
    await expect(page).toHaveURL(/s-xiaodi$/)
    await expect(said(page, '第 61 件事')).toBeInViewport()
    const lit = () => page.evaluate(() => document.getAnimations()
      .filter((each) => (each.effect as KeyframeEffect).getTiming().duration === 1800)
      .map((each) => ((each.effect as KeyframeEffect).target as HTMLElement).textContent!.match(/第 \d+ 件事/)?.[0]))
    await expect.poll(lit).toEqual(['第 61 件事'])
    await place(page, 1).click()
    await expect.poll(lit).toEqual(['第 62 件事'])
    await place(page, 1).click()
    await page.waitForTimeout(100)
    expect(await lit()).toEqual(['第 62 件事'])
  })

  test('what waited as it was found is gone to in the turn it is in by now', async ({ page }) => {
    await open(page)
    // One that was read already, and one of which no more than its line in the table of contents is here.
    await findsAs(page, [entryOf('s-xiaodi', 'brief', 'c-l191'), entryOf('s-xiaodi', 'brief', 'c-l60')], true)
    for (const [at, words] of [[0, '第 192 件事'], [1, '第 61 件事']] as const) {
      await expect(said(page, words)).not.toBeInViewport()
      await place(page, at).click()
      await expect(said(page, words)).toBeInViewport()
    }
  })

  test('they went on typing', async ({ page }) => {
    await open(page)
    const step = entryOf('s-xiaodi', 'tool', 'c-l60')
    await finds(page, step)
    const release = await hold(page, OLDER)
    await place(page, 0).click()
    const field = page.locator('.rail__field input')
    await field.click()
    await release()
    await expect(page.locator(`[data-entry~="${step.id}"]`)).toBeInViewport()
    await expect(field).toBeFocused()
  })
})

test('one that is pinned goes to the top and stays there, and back', async ({ page }) => {
  await open(page)
  const line = page.locator('[data-session="s-sanhuo"]')
  const head = page.locator('.rail__title', { hasText: '置顶' })
  await expect(head).toHaveCount(0)
  // Refused, it says why, and stays where it is; what goes on in the list meanwhile does not take that away.
  await page.route('**/pin', (route) => route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":{"code":"boom"}}' }), { times: 1 })
  await page.getByTestId('session-more').click()
  await page.getByRole('menuitem', { name: '置顶' }).click()
  await expect(page.getByTestId('agency-unpinned')).toBeVisible()
  await expect(head).toHaveCount(0)
  // Nor is it said at another one, where they went meanwhile.
  await page.getByTestId('session-more').click()
  let refuse = () => {}
  const asked = new Promise<void>((done) => { refuse = done })
  await page.route('**/pin', async (route) => { await asked; await route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":{"code":"boom"}}' }) }, { times: 1 })
  await page.getByRole('menuitem', { name: '置顶' }).click()
  await expect(page.getByTestId('agency-unpinned')).toHaveCount(0)
  await line.click()
  await expect(page).toHaveURL(/s-sanhuo$/)
  const answered = page.waitForResponse('**/pin')
  refuse()
  await answered
  await page.waitForTimeout(200)
  await expect(page.getByTestId('agency-unpinned')).toHaveCount(0)
  await line.click()
  // One that was sent out by another is there for a while only: it goes with that one, and has no pin.
  await expect(page.locator('[data-session="s-dagong"]')).toBeVisible()
  await expect(page.locator('[data-pin="s-dagong"]')).toHaveCount(0)
  await line.hover()
  await page.locator('[data-pin="s-sanhuo"]').click()
  await expect(head).toBeVisible()
  await expect.poll(() => mock.state.calls.filter((each) => each.path.endsWith('/pin')).map((each) => each.body)).toEqual([{ pinned: true }])
  const tops = () => page.evaluate(() => ['s-sanhuo', 's-xiaodi'].map((id) => document.querySelector(`[data-session="${id}"]`)!.getBoundingClientRect().top))
  await expect.poll(async () => { const [mine, other] = await tops(); return mine! < other! }).toBe(true)
  await page.reload()
  await expect(head).toBeVisible()
  // The same from the menu of the conversation.
  await line.click()
  await expect(page.locator('.head__title')).toHaveText(rowOf('s-sanhuo').name)
  await page.getByTestId('session-more').click()
  await page.getByRole('menuitem', { name: '取消置顶' }).click()
  await expect(head).toHaveCount(0)
  // Not taken because it is there no more, that is said all the same: the line that was pressed went with it.
  await page.route('**/pin', async (route) => {
    mock.push('sessions', { sessions: [], gone: ['s-sanhuo'] })
    await expect(line).toHaveCount(0)
    await route.fulfill({ status: 404, contentType: 'application/json', body: '{"detail":{"code":"no_familiar"}}' })
  }, { times: 1 })
  await line.hover()
  await page.locator('[data-pin="s-sanhuo"]').click()
  await expect(page.locator('.rail__list > .rail__said')).toHaveText('这只使魔已经不在了。')
  // A member its leader has made is under that one as well, and lasts.
  rowOf('s-dagong').lasts = true
  await page.reload()
  await expect(page.locator('[data-pin="s-dagong"]')).toHaveCount(1)
  // The pin takes the place of the time. Where there is none, among those put away, the time stays.
  const time = line.locator('.line__end')
  await line.hover()
  await expect(time).toHaveCSS('opacity', '0')
  mock.state.archived = [{ ...rowOf('s-sanhuo'), archived: true }]
  await page.getByTestId('agency-archived').click()
  await expect(page.locator('[data-pin]')).toHaveCount(0)
  await line.hover()
  await page.waitForTimeout(300)
  await expect(time).toHaveCSS('opacity', '1')
})

test.describe('with a finger', () => {
  test.use({ hasTouch: true })
  for (const reducedMotion of ['no-preference', 'reduce'] as const) test(`the end of a line opens it, and does not pin it unseen (motion: ${reducedMotion})`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion })
    await open(page)
    const pin = page.locator('[data-pin="s-sanhuo"]')
    const asked = () => mock.state.calls.filter((each) => each.path.endsWith('/pin')).map((each) => each.body)
    const { x, y } = await pin.evaluate((el) => { const box = el.getBoundingClientRect(); return { x: box.x + box.width / 2, y: box.y + box.height / 2 } })
    await page.touchscreen.tap(x, y)
    await expect(page).toHaveURL(/s-sanhuo$/)
    await expect(pin).toHaveCSS('opacity', '1')
    // One that comes down on it by now and slides away presses nothing, and has no say in where the next one comes down.
    await page.evaluate(() => addEventListener('pointerdown', ({ target }) => { (window as any).on = (target as Element).closest('[data-pin]')?.getAttribute('data-pin') }, true))
    // (Slowly, by what it says of the time: one that lifts in full flight leaves the list to coast, and what comes down next only stops that.
    // Here the list is at its end; the headless shell on Windows coasts on there all the same, and the next line that was touched did not open.)
    const finger = await page.context().newCDPSession(page)
    const began = Date.now() / 1000 - 4
    await finger.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }], timestamp: began })
    for (const [at, by] of [20, 50, 90].entries()) await finger.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: y + by }], timestamp: began + at + 1 })
    await finger.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [], timestamp: began + 4 })
    expect(await page.evaluate(() => (window as any).on)).toBe('s-sanhuo')
    await page.locator('[data-session="s-xiaodi"]').tap()
    await expect(page).toHaveURL(/s-xiaodi$/)
    await expect(pin).toHaveCSS('opacity', '0')
    await page.touchscreen.tap(x, y)
    await expect(page).toHaveURL(/s-sanhuo$/)
    expect(asked()).toEqual([])
    // It is to be seen there now, and is what the finger comes down on.
    await expect(pin).toHaveCSS('opacity', '1')
    await page.touchscreen.tap(x, y)
    await expect.poll(asked).toEqual([{ pinned: true }])
  })
})

test('that something handed over here is over is told while the window is not in front, once the user agreed', async ({ page }) => {
  await page.addInitScript(() => {
    const told: { title: string; body: string; tag: string }[] = []
    class Told {
      static permission = 'default'
      static requestPermission = async () => { Told.permission = 'granted'; return 'granted' }
      onclick: (() => void) | null = null
      constructor(title: string, { body, tag }: { body: string; tag: string }) { told.push({ title, body, tag }); Object.assign(window, { last: this }) }
      close() {}
    }
    Object.assign(window, { Notification: Told, told, away: false, brought: 0, nekoWindowControl: { restore: () => { (window as any).brought += 1 } } })
    document.hasFocus = () => !(window as any).away
  })
  const row = rowOf('s-xiaodi')
  const stands = (status: string, state: string, left_changes = false) => {
    const rev = mock.state.cursor += 1
    Object.assign(row, { state, ask: null, subagents_running: 0, last_active_at: Date.now() / 1000, commission: { ...row.commission, id: 'c-mine', title: '厨房那几箱', status, status_rev: rev, left_changes, by_user: true }, rev })
    mock.push('sessions', { sessions: [row] })
  }
  stands('working', 'working')
  await open(page)
  await page.getByTestId('notice-yes').click()
  await expect(page.getByTestId('notice-ask')).toHaveCount(0)
  const told = () => page.evaluate(() => (window as any).told)
  // In front, they see it.
  stands('done', 'idle')
  await expect(page.locator('.head__state')).toContainText('闲着')
  stands('working', 'working')
  await expect(page.locator('.head__state')).toContainText('在忙')
  expect(await told()).toEqual([])
  await page.evaluate(() => { (window as any).away = true })
  await page.getByTestId('to-colony').click()
  stands('done', 'idle')
  const mark = () => `neko-agency:c-mine:${(row.commission as any).status_rev}`
  await expect.poll(told).toEqual([{ title: `${row.name}办完了`, body: '厨房那几箱', tag: mark() }])
  await page.evaluate(() => (window as any).last.onclick())
  await expect(page).toHaveURL(/s-xiaodi$/)
  expect(await page.evaluate(() => (window as any).brought)).toBe(1)
  // Over once more is another one, and does not take the place of the first unheard; with changes left to see to, it is not stuck.
  stands('working', 'working')
  await expect(page.locator('.head__state')).toContainText('在忙')
  stands('blocked', 'idle', true)
  await expect.poll(async () => (await told()).slice(1)).toEqual([{ title: `${row.name}有改动等你看`, body: '厨房那几箱', tag: mark() }])
  // Not any more, once they say so.
  await page.getByTestId('session-more').click()
  // It says how it stands, and that it is of all of them.
  await expect(page.getByRole('menuitem', { name: '谁办完了都叫我' })).toContainText('开着')
  await page.getByRole('menuitem', { name: '谁办完了都叫我' }).click()
  stands('working', 'working')
  await expect(page.locator('.head__state')).toContainText('在忙')
  stands('failed', 'idle')
  await expect(page.locator('.head__state')).not.toContainText('在忙')
  expect(await told()).toHaveLength(2)
})
