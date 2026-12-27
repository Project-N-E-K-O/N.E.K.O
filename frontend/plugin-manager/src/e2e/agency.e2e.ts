/**
 * The agency's window against a stand-in for the host (`scripts/agency-mock.mjs`), which serves the
 * built application and pushes over a real event stream: one thing from being told to being done,
 * and what a conversation must not do to whoever reads it (jump, or lose what was typed).
 */
import { expect, test, type Page, type Route } from '@playwright/test'
import { createMock } from '../../scripts/agency-mock.mjs'

type Mock = ReturnType<typeof createMock>
let mock: Mock
let origin: string

test.beforeEach(async ({ page }) => {
  mock = createMock({ scene: 'idle', pace: 120 })
  origin = `http://127.0.0.1:${await mock.listen(0)}`
  await page.addInitScript(() => {
    localStorage.setItem('locale', 'zh-CN')
    localStorage.setItem('neko-dark-mode', 'false')
  })
})
test.afterEach(async () => { await mock.close() })

const field = (page: Page) => page.getByTestId('composer-field')
const card = (page: Page) => page.getByTestId('ask-card')
const scroller = (page: Page) => page.getByTestId('talk')
async function open(page: Page, session = 's-xiaodi') {
  await page.goto(`${origin}/ui/agency/s/${session}`)
  await expect(page.locator('.stream__inner.is-drawn')).toBeVisible()
  await expect.poll(() => [...mock.state.listeners].some((each) => each.sessions.includes(session))).toBe(true)
}
/** What is read out from now on. */
async function listen(page: Page) {
  await page.evaluate(() => {
    const said = ((window as unknown as { said: string[] }).said = [] as string[])
    const region = document.querySelector('.stream__aloud')!
    new MutationObserver(() => { if (region.textContent) said.push(region.textContent) }).observe(region, { subtree: true, childList: true, characterData: true })
  })
  return () => page.evaluate(() => (window as unknown as { said: string[] }).said)
}
/**
 * Lets a request that is held have its reply, a refusal where there is none, and is done once the page is through with it: that
 * nothing comes of it cannot be waited for. Not cut off: then the page asks first whether the host is there at all.
 */
async function replies(page: Page) {
  await page.evaluate(() => {
    const through = ((window as unknown as { through: Record<string, number> }).through = {} as Record<string, number>)
    const { open } = XMLHttpRequest.prototype
    XMLHttpRequest.prototype.open = function (this: XMLHttpRequest, ...given: unknown[]) {
      const { pathname } = new URL(String(given[1]), location.href)
      // In a turn of its own: behind all that waited for the reply, and the drawing of that.
      this.addEventListener('loadend', () => setTimeout(() => { through[pathname] = (through[pathname] ?? 0) + 1 }))
      Reflect.apply(open, this, given)
    }
  })
  return async (route: Route, json?: Record<string, unknown>, status = json ? 200 : 409) => {
    const { pathname } = new URL(route.request().url())
    const through = () => page.evaluate((path) => (window as unknown as { through: Record<string, number> }).through[path] ?? 0, pathname)
    const before = await through()
    await route.fulfill({ status, json: json ?? { detail: { code: 'not_taken' } } })
    await expect.poll(through).toBe(before + 1)
  }
}
/** What the row says of what is in hand, changed from elsewhere. Named after it: the page has taken the row once it goes by that name. */
async function inHand(page: Page, id: string, status: 'working' | 'blocked' | 'cancelled' | 'resting' | 'waiting_user' = 'working', ask: unknown = null) {
  const row = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  const state = status === 'blocked' || status === 'cancelled' ? 'idle' : status === 'resting' ? 'asleep' : status
  Object.assign(row, { name: `${id} ${status}`, state, ask, commission: { ...row.commission, id, status }, rev: mock.state.cursor += 1 })
  mock.push('sessions', { sessions: [row] })
  await expect(page.locator('.head__title')).toHaveText(row.name)
}
/** The host takes the answer, and what was asked goes on: `more` is what it says of that. */
async function notStopped(page: Page, more: Record<string, unknown> = {}) {
  await page.route('**/answer', async (route) => {
    const reply = await route.fetch({ postData: JSON.stringify({ ...route.request().postDataJSON(), then_stop: undefined }) })
    await route.fulfill({ response: reply, json: { ...await reply.json(), ...more } })
  })
}
const stops = () => mock.state.calls.filter((call) => call.path.endsWith('/stop')).map((call) => call.path)
const answers = () => mock.state.calls.filter((call) => call.path.endsWith('/answer')).map((call) => ({ ...call.body, request: undefined }))

test('one thing from being told to being done: the steps, a question, the answer, the reply', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(String(error)))
  await open(page)
  await field(page).fill('把清单按重量排一下')
  await field(page).press('Enter')

  const turn = page.locator('.turn').last()
  await expect(turn.getByText('把清单按重量排一下')).toBeVisible()
  await expect(turn).toHaveAttribute('data-end', 'open')
  // Open while it goes on.
  await expect(turn.getByTestId('process').first()).toHaveAttribute('data-open', 'true')

  await expect(card(page)).toBeVisible()
  await expect(card(page).getByTestId('ask-whole')).toContainText('python tidy.py --write')
  await expect(field(page)).toBeHidden()
  // The keys are let go by for a moment: the user was typing a second ago.
  await page.waitForTimeout(700)
  await page.keyboard.press('Enter')
  await expect(card(page)).toHaveCount(0)
  expect(answers()).toEqual([{ choice: 'once', question_id: expect.stringMatching(/^q-/) }])
  // The keys are the input's again.
  await expect(field(page)).toBeFocused()

  await expect(turn).toHaveAttribute('data-end', 'done')
  await expect(turn.locator('.reply')).toHaveCount(1)
  await expect(turn.locator('.reply li')).toHaveCount(3)
  // Folded by itself the moment it was done; what was changed is listed at the end.
  await expect(turn.getByTestId('process').first()).toHaveAttribute('data-open', 'false')
  await expect(turn.getByTestId('turn-files')).toContainText('notes/todo.md')
  await expect(page.locator('[data-session="s-xiaodi"]')).toHaveAttribute('data-status', 'idle')
  expect(errors).toEqual([])
})

test('a word in passing, and stopping it', async ({ page }) => {
  mock.set('working')
  await open(page)
  await field(page).fill('先别删旧的')
  await page.getByTestId('composer-send').click()
  await expect(page.locator('.turn').last().getByText('先别删旧的')).toBeVisible()
  // Said once, not once by the page and once by the host.
  await expect(page.getByText('先别删旧的')).toHaveCount(1)
  await page.getByTestId('composer-stop').click()
  await expect(page.locator('.turn').last()).toHaveAttribute('data-end', 'stopped')
  await expect(page.getByTestId('composer-stop')).toHaveCount(0)
  // Stopped, its steps stay to be seen.
  await expect(page.locator('.turn').last().getByTestId('process').first()).toHaveAttribute('data-open', 'true')
})

test('cut off from its service it says that it tries again, until something else comes of it', async ({ page }) => {
  await open(page)
  const of = { turn: 'c-off/1', commission: 'c-off' }
  const put = (type: string, id: string, more = {}) => {
    const cursor = mock.state.cursor += 1
    mock.push('item', { session: 's-xiaodi', entry: { type, id, cursor, at: Date.now() / 1000, ...of, ...more } })
    return cursor
  }
  const line = page.getByTestId('turn-retrying')
  const cursor = put('turn', of.turn, { ended_at: null, end: null })
  put('brief', 'c-off:2', { from: 'user', human: true, text: '把书房的箱子编上号' })
  await expect(page.getByText('把书房的箱子编上号')).toBeVisible()
  await expect(line).toHaveCount(0)
  put('retrying', 'c-off:3')
  // Whose service it is: the name of its kind.
  await expect(line).toHaveText('DeepSeek Harness 的请求没成功，正在重试')
  put('brief', 'c-off:4', { from: 'user', human: true, text: '先编书架上的' })
  await expect(page.getByText('先编书架上的')).toBeVisible()
  await expect(line).toBeVisible()
  mock.push('delta', { session: 's-xiaodi', entry: 'c-off:5', type: 'reply', ...of, text: '这就去编' })
  await expect(page.getByText('这就去编')).toBeVisible()
  await expect(line).toHaveCount(0)
  put('reply', 'c-off:5', { text: '这就去编。' })
  put('retrying', 'c-off:6')
  await expect(line).toBeVisible()
  put('turn', of.turn, { cursor, ended_at: Date.now() / 1000, end: 'failed', reason: '一直连不上' })
  await expect(page.getByTestId('turn-trouble').last()).toContainText('一直连不上')
  await expect(line).toHaveCount(0)
})

test('at work, and nothing is heard of it: how long is said, also before it began, and the same after the page is loaded anew', async ({ page }) => {
  const start = Date.now()
  await page.clock.install({ time: start })
  const mine = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  const stands = (state: string, status: string, ago: number) => {
    Object.assign(mine, { state, last_active_at: start / 1000 - ago, rev: mock.state.cursor += 1, commission: { id: 'c-still', title: '编号', status, started_at: start / 1000 - ago, stuck_on_runtime: null } })
    mock.push('sessions', { sessions: [mine] })
  }
  const line = page.getByTestId('still')
  // Sent to work two minutes ago, and not a word since: there is no turn yet.
  stands('working', 'working', 110)
  await open(page)
  // What is being said just now the page may not have heard yet: it listens first. (Its clock goes on by itself as well: it
  // is not drawn while that stands still. Far from the ten seconds, a slow computer makes no difference.)
  await page.clock.runFor(3000)
  await expect(line).toHaveCount(0)
  await page.clock.runFor(9000)
  await expect(line).toHaveText('已经 2 分钟没有动静')
  await page.reload()
  await expect(page.locator('.stream__inner.is-drawn')).toBeVisible()
  await page.clock.runFor(12_000)
  await expect(line).toHaveText('已经 2 分钟没有动静')
  // It asks: it is the user's turn then, for as long as they like. Nor is one at work that waits for its turn, or is done, let go of or not yet.
  for (const [state, status] of [['waiting_user', 'waiting_user'], ['idle', 'queued'], ['working', 'done'], ['idle', 'done']] as const) {
    stands(state, status, 240)
    await expect(line).toHaveCount(0)
    stands('working', 'working', 240)
    await expect(line).toHaveText('已经 4 分钟没有动静')
  }
  // A notice before its turn begins: that is something, whatever the user said to it is not.
  const between = (type: string, id: string, more = {}) => mock.push('item', { session: 's-xiaodi', entry: { type, id, cursor: mock.state.cursor += 1, at: start / 1000 + 20, turn: null, commission: 'c-still', ...more } })
  between('brief', 'c-still:a', { from: 'user', human: true, text: '先编书架上的' })
  await expect(line).toHaveText('已经 4 分钟没有动静')
  between('notice', 'c-still:b', { code: 'model_fallback', level: 'warn', params: { model: 'other' } })
  await expect(page.locator('[data-notice="model_fallback"]')).toBeVisible()
  await expect(line).toHaveCount(0)
  // The first sign of it: the turn begins, and says from now on itself how long nothing is heard.
  const of = { turn: 'c-still/1', commission: 'c-still' }
  const put = (type: string, id: string, more = {}) => mock.push('item', { session: 's-xiaodi', entry: { type, id, cursor: mock.state.cursor += 1, at: start / 1000 + 25, ...of, ...more } })
  put('turn', of.turn, { ended_at: null, end: null })
  put('reply', 'c-still:2', { text: '先看一眼书房。' })
  await expect(page.getByText('先看一眼书房。')).toBeVisible()
  await expect(line).toHaveCount(0)
  await page.clock.runFor(95_000)
  await expect(page.locator('.turn').last().getByTestId('still')).toHaveText('已经 1 分钟没有动静')
  await expect(line).toHaveCount(1)
})

test('a question that comes while the user types takes no key meant for the input, and keeps what was typed', async ({ page }) => {
  mock.set('asking')
  const row = structuredClone(mock.state.sessions[0])
  const quiet = { ...row, state: 'working', ask: null, commission: { ...row.commission, status: 'working' } }
  mock.state.sessions[0] = quiet
  await open(page)
  await field(page).pressSequentially('顺便把箱子')
  mock.state.sessions[0] = row
  mock.push('sessions', { sessions: [row] })
  await expect(card(page)).toBeVisible()
  await page.keyboard.press('Enter')
  await page.waitForTimeout(150)
  expect(answers()).toEqual([])
  await expect(page.getByTestId('draft-kept')).toContainText('顺便把箱子')

  await page.waitForTimeout(700)
  await page.keyboard.press('Escape')
  await expect(card(page)).toHaveCount(0)
  expect(answers()).toEqual([{ choice: 'deny', question_id: 'q-rm' }])
  await expect(field(page)).toHaveValue('顺便把箱子')
})

test('a question that comes takes the keys only from whoever does not use them elsewhere', async ({ page }) => {
  mock.set('asking')
  const row = structuredClone(mock.state.sessions[0])
  const at = (changes: Record<string, unknown>) => {
    mock.state.sessions[0] = { ...row, ...changes, rev: mock.state.cursor += 1 }
    mock.push('sessions', { sessions: [mock.state.sessions[0]] })
  }
  const working = { state: 'working', ask: null, commission: { ...row.commission, status: 'working' } }
  mock.state.sessions[0] = { ...row, ...working }
  await open(page)
  // Looking for another familiar meanwhile.
  await page.getByTestId('agency-find').click()
  const find = page.getByRole('searchbox')
  await find.pressSequentially('侦')
  at({})
  await expect(card(page)).toBeVisible()
  await expect(find).toBeFocused()
  await page.keyboard.press('Enter')
  await page.keyboard.press('1')
  await page.waitForTimeout(200)
  expect(answers()).toEqual([])
  // Another one in its place does not take them either.
  at({ ask: { ...row.ask, id: 'q-next' } })
  await page.waitForTimeout(300)
  await expect(find).toBeFocused()

  // Pressed with the mouse, a line of the list uses no keys: the question has them.
  at(working)
  await expect(card(page)).toHaveCount(0)
  await find.fill('')
  await page.locator('[data-session="s-xiaodi"]').click()
  await page.waitForTimeout(2_200)
  at({ ask: { ...row.ask, id: 'q-last' } })
  await expect(card(page)).toBeFocused()
})

test('a question answered in another window folds up here and says how', async ({ page, context }) => {
  mock.set('asking')
  await open(page)
  await expect(card(page)).toBeVisible()
  const other = await context.newPage()
  await other.goto(`${origin}/ui/agency/s/s-xiaodi`)
  await other.getByTestId('ask-main').click()
  await expect(page.getByTestId('ask-elsewhere')).toContainText('只这一次')
  await expect(field(page)).toBeVisible({ timeout: 4000 })
})

test('scrolled up, a conversation stays where it is while more is written below and read in above', async ({ page }) => {
  mock.set('long')
  const last = mock.state.journals.get('s-xiaodi')!.filter((entry) => entry.type === 'turn').pop()!
  Object.assign(last, { ended_at: null, end: null })
  await open(page)
  const bottom = () => scroller(page).evaluate((el) => Math.round(el.scrollHeight - el.scrollTop - el.clientHeight))
  await expect.poll(bottom).toBeLessThan(4)
  // Of two hundred turns only those near the screen are drawn.
  expect(await page.locator('.turn').count()).toBeLessThan(30)

  await scroller(page).hover()
  await page.mouse.wheel(0, -2600)
  await expect(page.getByTestId('to-latest')).toBeVisible()
  await expect(page.locator('.turn__wait')).toHaveCount(0)
  await page.waitForTimeout(300)
  const first = () => scroller(page).evaluate((el) => {
    const top = el.getBoundingClientRect().top
    const seen = [...el.querySelectorAll<HTMLElement>('.turn')].find((turn) => turn.getBoundingClientRect().bottom > top + 40)!
    return [seen.dataset.turn, Math.round(seen.getBoundingClientRect().top - top)]
  })
  const before = await first()
  for (let at = 0; at < 6; at += 1) mock.push('delta', { session: 's-xiaodi', entry: 'more', type: 'reply', turn: last.id, commission: last.commission, text: '又写了一段。\n\n' })
  await page.waitForTimeout(300)
  expect(await first()).toEqual(before)

  // Up through what is not read yet: no step of the wheel moves the text by more than the wheel did.
  for (let at = 0; at < 6; at += 1) {
    const [id, top] = await first() as [string, number]
    await page.mouse.wheel(0, -300)
    await page.waitForTimeout(250)
    const now = await page.locator(`[data-turn="${id}"]`).evaluate((el) => Math.round(el.getBoundingClientRect().top - el.closest('.stream__scroll')!.getBoundingClientRect().top))
    expect(Math.abs(now - top - 300)).toBeLessThanOrEqual(2)
  }
  await page.getByTestId('to-latest').click()
  await expect.poll(bottom).toBeLessThan(4)
})

test('while a lot is written it goes along, and lets go at the first turn of the wheel', async ({ page }) => {
  mock.set('long')
  const last = mock.state.journals.get('s-xiaodi')!.filter((entry) => entry.type === 'turn').pop()!
  Object.assign(last, { ended_at: null, end: null })
  await open(page)
  const bottom = () => scroller(page).evaluate((el) => Math.round(el.scrollHeight - el.scrollTop - el.clientHeight))
  const top = () => scroller(page).evaluate((el) => Math.round(el.scrollTop))
  await expect.poll(bottom).toBeLessThan(4)
  const writing = setInterval(() => mock.push('delta', { session: 's-xiaodi', entry: 'more', type: 'reply', turn: last.id, commission: last.commission, text: '又写了一段。\n\n' }), 15)
  try {
    await page.waitForTimeout(800)
    await expect(page.getByTestId('to-latest')).toHaveCount(0)
    await expect.poll(bottom).toBeLessThan(40)
    await scroller(page).hover()
    for (let at = 0; at < 6; at += 1) {
      if (at % 2) await page.keyboard.press('PageUp')
      else await page.mouse.wheel(0, -240)
      await page.waitForTimeout(350)
      const stands = await top()
      expect(await bottom()).toBeGreaterThan(200)
      await page.waitForTimeout(150)
      expect(Math.abs(await top() - stands)).toBeLessThanOrEqual(1)
      await page.getByTestId('to-latest').click()
      await expect(page.getByTestId('to-latest')).toHaveCount(0)
      await expect.poll(bottom).toBeLessThan(40)
    }
  } finally {
    clearInterval(writing)
  }
})

test('while a lot is written, the bar can be dragged up without being pulled back, and stays where it was let go', async ({ page }) => {
  mock.set('long')
  const last = mock.state.journals.get('s-xiaodi')!.filter((entry) => entry.type === 'turn').pop()!
  Object.assign(last, { ended_at: null, end: null })
  await open(page)
  const bottom = () => scroller(page).evaluate((el) => Math.round(el.scrollHeight - el.scrollTop - el.clientHeight))
  await expect.poll(bottom).toBeLessThan(4)
  const writing = setInterval(() => mock.push('delta', { session: 's-xiaodi', entry: 'more', type: 'reply', turn: last.id, commission: last.commission, text: '又写了一段。\n\n' }), 15)
  try {
    const box = (await scroller(page).boundingBox())!
    const x = box.x + box.width - 3
    const y = box.y + box.height - 12
    // The bar shows where the pointer comes near.
    await page.mouse.move(x - 40, y - 60)
    await page.mouse.move(x, y, { steps: 5 })
    await page.waitForTimeout(300)
    // How far it was pulled back down, each time that it was, once it had left the end.
    await scroller(page).evaluate((el) => {
      const back = ((window as unknown as { back: number[] }).back = [] as number[])
      let least = Infinity
      let last = el.scrollTop
      const look = () => {
        const top = el.scrollTop
        if (top > least + 50) back.push(Math.round(top - least))
        // It has left the end only as it goes up. A lot written between two frames also puts the end far away, until the
        // conversation goes along with it: that is not being pulled back.
        if (top < last && el.scrollHeight - el.clientHeight - top > 60) least = Math.min(least, top)
        last = top
      }
      el.addEventListener('scroll', look, { capture: true })
      const frame = () => {
        look()
        requestAnimationFrame(frame)
      }
      frame()
    })
    await page.mouse.down()
    for (let at = 1; at <= 20; at += 1) {
      await page.mouse.move(x, y - at * 2)
      await page.waitForTimeout(16)
    }
    await page.mouse.up()
    const top = await scroller(page).evaluate((el) => el.scrollTop)
    expect(await page.evaluate(() => (window as unknown as { back: number[] }).back)).toEqual([])
    expect(await bottom()).toBeGreaterThan(1000)
    await page.waitForTimeout(300)
    expect(Math.abs(await scroller(page).evaluate((el) => el.scrollTop) - top)).toBeLessThanOrEqual(1)
  } finally {
    clearInterval(writing)
  }
})

test('scrolling in the output of a step is not leaving the end of the conversation, until that output is at its top', async ({ page }) => {
  mock.set('long')
  const list = mock.state.journals.get('s-xiaodi')!
  const last = list.filter((entry) => entry.type === 'turn').pop()!
  const step = list.filter((entry) => entry.type === 'tool').pop()!
  Object.assign(step, { result_full: { commission: step.commission, seq: 1, field: 'result', size: 5000 } })
  Object.assign(last, { ended_at: null, end: null })
  await open(page)
  const turn = page.locator('.turn', { has: page.getByTestId('process') }).last()
  // Pressed in the page: to get at what is still unfolding, the test's own click would scroll the conversation.
  // The process of a turn that is still at work stands open.
  await expect(turn.getByTestId('process')).toHaveAttribute('data-open', 'true')
  for (const each of [turn.locator('.step__line').last(), turn.getByTestId('read-whole')]) await each.evaluate((el: HTMLElement) => el.click())
  const output = turn.getByTestId('step-output').locator('pre')
  await expect.poll(() => output.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeGreaterThan(400)
  const bottom = () => scroller(page).evaluate((el) => Math.round(el.scrollHeight - el.scrollTop - el.clientHeight))
  await expect.poll(bottom).toBeLessThan(4)
  const write = () => mock.push('delta', { session: 's-xiaodi', entry: 'more', type: 'reply', turn: last.id, commission: last.commission, text: '又写了一段。\n\n又写了一段。\n\n' })
  await output.evaluate((el) => { el.scrollTop = 300 })
  // Unfolded, and lying still.
  await page.waitForTimeout(600)
  const box = (await output.boundingBox())!
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.wheel(0, -100)
  await expect.poll(() => output.evaluate((el) => el.scrollTop)).toBe(200)
  // To have the keys alone: to get it into view whole, the browser would scroll the conversation.
  await output.evaluate((el: HTMLElement) => el.focus({ preventScroll: true }))
  await page.keyboard.press('ArrowUp')
  await expect.poll(() => output.evaluate((el) => el.scrollTop)).toBeLessThan(170)
  write()
  await page.waitForTimeout(250)
  await expect(page.getByTestId('to-latest')).toHaveCount(0)
  expect(await bottom()).toBeLessThan(4)
  // At its top there is nothing left to scroll in it: from there on it is the conversation that goes up.
  await output.evaluate((el) => { el.scrollTop = 0 })
  await page.waitForTimeout(250)
  await page.mouse.wheel(0, -100)
  write()
  await expect(page.getByTestId('to-latest')).toBeVisible()
})

test('nobody touching it, it goes along through whatever is drawn, folded and slid in below, and reads out each reply', async ({ page }) => {
  mock.set('idle')
  await page.setViewportSize({ width: 1440, height: 700 })
  await open(page)
  await page.evaluate(() => {
    const seen = ((window as unknown as { left: number }).left = 0)
    const look = () => {
      if (document.querySelector('[data-testid="to-latest"]')) (window as unknown as { left: number }).left += 1
      requestAnimationFrame(look)
    }
    look()
    return seen
  })
  const aloud = await listen(page)
  for (let at = 0; at < 2; at += 1) {
    await field(page).fill(`再办一件 ${at}`)
    await field(page).press('Enter')
    await page.getByTestId('ask-main').click()
    await expect(page.getByTestId('composer-stop')).toBeVisible()
    await expect(page.getByTestId('composer-stop')).toHaveCount(0)
    await page.waitForTimeout(500)
  }
  expect(await page.evaluate(() => (window as unknown as { left: number }).left)).toBe(0)
  // The same words twice are two replies.
  expect((await aloud()).map((text) => text.slice(0, 4))).toEqual(['办好了：', '办好了：'])
  expect(await scroller(page).evaluate((el) => el.scrollTop > 200 && el.scrollHeight - el.scrollTop - el.clientHeight < 4)).toBe(true)
})

test('one stuck on a kind that will not start is done in-house at a press', async ({ page }) => {
  mock.set('stuck')
  await open(page)
  const trouble = page.getByTestId('turn-trouble')
  await expect(trouble).toContainText('DeepSeek Harness')
  await expect(trouble).toContainText('它的程序没装')
  await expect(trouble).not.toContainText('dsh')
  await expect(page.locator('[data-session="s-xiaodi"]')).toHaveAttribute('data-status', 'failed')
  await trouble.getByTestId('trouble-act').click()
  await expect(card(page)).toBeVisible()
  expect(mock.state.calls.map((call) => call.path)).toContain('/console/commissions/c-7/use-builtin')
})

test('the colony when nobody is chosen: her one lit button leads to the one that has waited longest', async ({ page }) => {
  mock.set('home')
  await page.goto(`${origin}/ui/agency`)
  await expect(page.getByTestId('her-word')).toContainText('有 2 只在等你')
  await expect(page.locator('.nk-btn--primary')).toHaveCount(1)
  await page.getByTestId('her-action').click()
  await expect(page).toHaveURL(/\/agency\/s\/s-junshi$/)
  await expect(card(page)).toContainText('周报按哪天截')
  await page.keyboard.press('2')
  await expect(card(page).getByRole('radio', { name: '周日' })).toBeChecked()
  await page.keyboard.press('Enter')
  await expect(card(page)).toHaveCount(0)
  expect(answers()).toEqual([{ selected: { 0: ['周日'] }, question_id: 'q-week' }])
})

test('goes on by asking when the stream is lost, and catches up when it is back', async ({ page }) => {
  await open(page)
  await page.route('**/console/stream*', (route) => route.abort())
  for (const each of mock.state.listeners) each.response.destroy()
  mock.state.sessions.push({ ...structuredClone(mock.state.sessions[0]), id: 's-late', name: '新来的' })
  await expect(page.locator('[data-session="s-late"]')).toBeVisible({ timeout: 12_000 })
})

test('what is new is not taken for read while the conversation could not be brought up to date', async ({ page }) => {
  await open(page)
  const session = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  await page.route('**/console/stream*', (route) => route.abort())
  await page.route('**/sessions/s-xiaodi/journal*', (route) => route.abort())
  for (const each of mock.state.listeners) each.response.destroy()
  const reads = () => mock.state.calls.filter((call) => call.path.endsWith('/s-xiaodi/read')).map((call) => call.body.cursor)
  // Something came of it that the journal cannot be asked for: only the list tells.
  const last = mock.state.journals.get('s-xiaodi')!.filter((entry) => entry.type === 'turn').pop()!
  mock.state.journals.get('s-xiaodi')!.push({ type: 'reply', id: 'new', cursor: 5000, rev: 5000, at: last.at, turn: last.id, commission: last.commission, text: '新写的' })
  Object.assign(session, { unread: true, cursor: 5000, name: '改了名的' })
  await expect(page.locator('[data-session="s-xiaodi"]')).toContainText('改了名的', { timeout: 12_000 })
  await page.waitForTimeout(1_500)
  expect(reads()).not.toContain(5000)
  await page.unroute('**/sessions/s-xiaodi/journal*')
  await expect.poll(reads, { timeout: 8_000 }).toContain(5000)
})

test('a conversation that was put away opens at its address, and one that is nowhere says so', async ({ page }) => {
  await page.goto(`${origin}/ui/agency/s/${mock.state.archived[0]!.id}`)
  await expect(page.getByTestId('archived-note')).toBeVisible()
  await page.goto(`${origin}/ui/agency/s/s-nowhere`)
  await expect(page.locator('.session__gone')).toBeVisible()
})

test('a connection that breaks for a moment misses nothing and shows nothing twice', async ({ page }) => {
  await open(page)
  const asked: string[] = []
  page.on('request', (request) => { if (request.url().includes('/console/sessions')) asked.push(request.url()) })
  const last = mock.state.journals.get('s-xiaodi')!.filter((entry) => entry.type === 'turn').pop()!
  const said = (id: string, text: string) => ({ session: 's-xiaodi', entry: { type: 'reply', id, cursor: mock.state.cursor + 1, at: Date.now() / 1000, turn: last.id, commission: last.commission, text } })
  mock.push('item', said('one', '断线之前说的'))
  await expect(scroller(page).getByText('断线之前说的')).toHaveCount(1)
  for (const each of [...mock.state.listeners]) each.response.destroy()
  await expect.poll(() => mock.state.listeners.size).toBe(0)
  mock.push('item', said('one', '断线之前说的，又补了半句'))
  mock.push('item', said('two', '断着的时候说的'))
  await expect(scroller(page).getByText('断着的时候说的')).toBeVisible()
  await expect(scroller(page).getByText('断线之前说的')).toHaveCount(1)
  await expect(scroller(page).getByText('又补了半句')).toBeVisible()
  // Taken from the stream: nothing had to be read again. (How the familiar stands is no part of the conversation, and is
  // read by a clock of its own: once a second at most, which may come due in between.)
  expect(asked.filter((url) => !/\/(read|meter)$/.test(url))).toEqual([])
})

test('back to the latest: on the edge of the input and in its column, however wide the window is', async ({ page }) => {
  mock.set('long')
  for (const width of [1440, 1000]) {
    await page.setViewportSize({ width, height: 720 })
    await open(page)
    await scroller(page).hover()
    await page.mouse.wheel(0, -1600)
    const button = (await page.getByTestId('to-latest').boundingBox())!
    const input = (await page.getByTestId('composer').boundingBox())!
    expect(Math.abs(button.x + button.width - input.x - input.width)).toBeLessThanOrEqual(1)
    expect(input.y - button.y - button.height).toBeGreaterThan(0)
    expect(input.y - button.y - button.height).toBeLessThan(30)
    // What lies under it fades out while it is there, and only then.
    const fade = () => scroller(page).evaluate((el) => parseFloat(getComputedStyle(el).getPropertyValue('--stream-fade')))
    await expect.poll(fade).toBeGreaterThan(input.y - button.y)
    await page.getByTestId('to-latest').click()
    await expect(page.getByTestId('to-latest')).toHaveCount(0)
    await expect.poll(fade).toBe(14)
  }
})

test('the list is as wide as it was dragged, within its bounds, also after opening the window anew', async ({ page }) => {
  await open(page)
  const width = () => page.locator('.rail').evaluate((el) => el.getBoundingClientRect().width)
  const drag = async (by: number) => {
    const box = (await page.getByRole('separator').boundingBox())!
    await page.mouse.move(box.x + 4, 400)
    await page.mouse.down()
    await page.mouse.move(box.x + 4 + by, 400, { steps: 4 })
    await page.mouse.up()
  }
  expect(await width()).toBe(300)
  await drag(30)
  expect(await width()).toBe(330)
  await drag(200)
  expect(await width()).toBe(360)
  await open(page)
  expect(await width()).toBe(360)
  await drag(-300)
  expect(await width()).toBe(264)
})

test('made narrow, the list shows everybody, whatever it was asked to leave out before', async ({ page }) => {
  await open(page)
  const heads = page.locator('.rail [data-session]')
  const all = await heads.count()
  await page.locator('.rail__head[data-group="project:周报"]').click()
  await page.getByTestId('agency-find').click()
  await page.locator('.rail__field input').fill('猫小弟')
  await expect(heads).toHaveCount(1)
  await page.setViewportSize({ width: 1000, height: 720 })
  await expect(heads).toHaveCount(all)
  await page.setViewportSize({ width: 1440, height: 900 })
  await expect(heads).toHaveCount(1)
  await page.locator('.rail__field input').fill('')
  await page.getByTestId('agency-archived').click()
  await expect(page.locator(`.rail [data-session="${mock.state.archived[0]!.id}"]`)).toBeVisible()
  // Those put away stay where they are looked at, and there is a way back, however narrow it is.
  await page.setViewportSize({ width: 1000, height: 720 })
  await expect(heads).toHaveCount(mock.state.archived.length)
  await page.getByTestId('agency-archived').click()
  await expect(heads).toHaveCount(all)
  await page.getByTestId('agency-archived').click()
  await page.locator(`.rail [data-session="${mock.state.archived[0]!.id}"]`).click()
  await expect(page.getByTestId('archived-note')).toBeVisible()
})

test('from any conversation there is a way back to the colony', async ({ page }) => {
  for (const width of [1440, 1000]) {
    await page.setViewportSize({ width, height: 800 })
    await open(page)
    await page.getByTestId('to-colony').click()
    await expect(page).toHaveURL(/\/agency$/)
    await expect(page.locator('.home')).toBeVisible()
  }
})

test('of a kind of which it is not known what it can do, nothing is offered and nothing is said, until it is', async ({ page }) => {
  mock.set('working')
  await page.route('**/console/runtimes', (route) => route.abort())
  await open(page)
  await expect(page.getByTestId('under-kind')).toBeVisible()
  await expect(page.getByTestId('under-permission')).toHaveCount(0)
  await page.unroute('**/console/runtimes')
  await expect(page.getByTestId('under-permission')).toContainText('跑命令前先问', { timeout: 8_000 })
})

test('narrow, the rest of a large group is a press away as well', async ({ page }) => {
  const one = mock.state.sessions.find((each) => each.id === 's-zhencha')!
  for (let at = 0; at < 9; at += 1) mock.state.sessions.push({ ...structuredClone(one), id: `x${at}`, name: `帮手${at}`, unread: false, state: 'idle', last_active_at: one.last_active_at - 100 - at })
  await page.setViewportSize({ width: 1000, height: 1100 })
  await open(page)
  const last = page.locator('.rail [data-session="x8"]')
  await expect(last).toHaveCount(0)
  const more = page.locator('.rail__more')
  const [rail, button] = [(await page.locator('.rail').boundingBox())!, (await more.boundingBox())!]
  expect(button.x).toBeGreaterThanOrEqual(rail.x)
  expect(button.x + button.width).toBeLessThanOrEqual(rail.x + rail.width)
  await more.click()
  await last.click()
  await expect(page).toHaveURL(/\/s\/x8$/)
})

test('a reply that is still on its way is not taken for read', async ({ page }) => {
  // One turn longer than a page, its beginning not to be had yet.
  const list = mock.state.journals.get('s-xiaodi')!
  const last = list.filter((entry) => entry.type === 'turn').pop()!
  const turn = { ...last, id: 'c-long/1', turn: 'c-long/1', commission: 'c-long', cursor: 4000, rev: 4121 }
  list.push(turn, ...Array.from({ length: 120 }, (_, at) => ({ type: 'reply', id: `c-long:${at}`, cursor: 4001 + at, rev: 4001 + at, at: last.at, turn: turn.id, commission: 'c-long', text: `第 ${at} 段` })))
  Object.assign(mock.state.sessions.find((each) => each.id === 's-xiaodi')!, { unread: true, cursor: 4121 })
  await page.route('**/journal?*before=*', (route) => route.abort())
  await open(page)
  await page.waitForTimeout(2_000)
  const reads = () => mock.state.calls.filter((call) => call.path.endsWith('/s-xiaodi/read')).map((call) => call.body.cursor)
  expect(reads()).toEqual([])
  await page.unroute('**/journal?*before=*')
  await page.getByText('再读一次').last().click()
  await expect.poll(reads).toEqual([4121])
})

/** A turn of many entries, at the end of the conversation. */
function longTurn(count: number) {
  const list = mock.state.journals.get('s-xiaodi')!
  const last = list.filter((entry) => entry.type === 'turn').pop()!
  const turn = { ...last, id: 'c-long/1', turn: 'c-long/1', commission: 'c-long', cursor: 4000, rev: 4001 + count }
  const said = Array.from({ length: count }, (_, at) => ({ type: 'reply', id: `c-long:${at}`, cursor: 4001 + at, rev: 4001 + at, at: last.at, turn: turn.id, commission: 'c-long', text: `第 ${at} 段` }))
  list.push(turn, ...said)
  return said
}

test('a long reply that came while nothing was heard is read out once, and whole', async ({ page }) => {
  mock.set('idle')
  await open(page)
  const aloud = await listen(page)
  longTurn(300)
  // It takes two pages, and the second does not come at first.
  let pages = 0
  await page.route('**/journal?since=*', (route) => ((pages += 1) === 2 ? route.abort() : route.continue()))
  mock.push('gap', {})
  await expect.poll(() => pages).toBe(2)
  await page.waitForTimeout(300)
  expect(await aloud()).toEqual([])
  await expect(page.locator('[data-turn="c-long/1"]')).toHaveCount(0)
  await expect.poll(async () => (await aloud()).length, { timeout: 8_000 }).toBe(1)
  expect((await aloud())[0]).toContain('第 0 段')
  expect((await aloud())[0]).toContain('第 299 段')
})

test('what changed far up in a long turn is there after something was missed, without reading it all again', async ({ page }) => {
  const said = longTurn(120)
  await open(page)
  const shown = page.locator('[data-turn="c-long/1"]')
  await expect(shown).toContainText('第 2 段')
  const again: string[] = []
  page.on('request', (request) => { if (/[?&]before=/.test(request.url())) again.push(request.url()) })
  Object.assign(said[2]!, { text: '改过一次', rev: 4200 })
  Object.assign(said[119]!, { text: '末尾也改了', rev: 4201 })
  mock.push('gap', {})
  await expect(shown).toContainText('改过一次')
  await expect(shown).toContainText('末尾也改了')
  expect(again).toEqual([])
})

test('answered here, it never says that it was answered elsewhere, whichever comes first: the push or the reply', async ({ page }) => {
  mock.set('asking')
  await open(page)
  await page.route('**/answer', async (route) => {
    const reply = await route.fetch()
    // Pushed long since.
    await page.waitForTimeout(500)
    await route.fulfill({ response: reply })
  })
  const seen: string[] = []
  await page.exposeFunction('sawElsewhere', () => seen.push('elsewhere'))
  await page.evaluate(() => new MutationObserver(() => {
    if (document.querySelector('[data-testid="ask-elsewhere"]')) (window as unknown as { sawElsewhere: () => void }).sawElsewhere()
  }).observe(document.body, { subtree: true, childList: true }))
  await page.getByTestId('ask-main').click()
  await expect(card(page)).toHaveCount(0)
  await page.waitForTimeout(900)
  expect(seen).toEqual([])
  await expect(field(page)).toBeVisible()
})

test('an answer that fails late says nothing of the next question, which was answered as well', async ({ page }) => {
  mock.set('asking')
  await open(page)
  const reply = await replies(page)
  const held: Route[] = []
  await page.route('**/answer', (route) => { held.push(route) })
  const row = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  const say = (changes: Record<string, unknown>) => {
    Object.assign(row, changes, { rev: mock.state.cursor += 1 })
    mock.push('sessions', { sessions: [row] })
  }
  const asked = row.ask
  await page.getByTestId('ask-main').click()
  await expect.poll(() => held.length).toBe(1)
  // Settled elsewhere, and the next one asked, before the host says so.
  say({ state: 'working', ask: null })
  await expect(card(page)).toHaveCount(0)
  say({ state: 'waiting_user', ask: { ...asked, id: 'q-next' } })
  await expect(card(page)).toBeVisible()
  const seen: string[] = []
  await page.exposeFunction('sawElsewhere', () => seen.push('elsewhere'))
  await page.evaluate(() => new MutationObserver(() => {
    if (document.querySelector('[data-testid="ask-elsewhere"]')) (window as unknown as { sawElsewhere: () => void }).sawElsewhere()
  }).observe(document.body, { subtree: true, childList: true }))
  await page.getByTestId('ask-main').click()
  await expect.poll(() => held.length).toBe(2)
  await reply(held[0]!)
  say({ state: 'working', ask: null })
  await expect(card(page)).toHaveCount(0)
  await reply(held[1]!, { success: true })
  expect(seen).toEqual([])
  await expect(page.locator('.heed')).toHaveCount(0)
  await expect(field(page)).toBeVisible()
})

test('refused with a word, and stopped, is one answer: that the word did not arrive is said, and stays', async ({ page }) => {
  mock.set('asking')
  await open(page)
  await page.route('**/answer', async (route) => {
    const reply = await route.fetch()
    await route.fulfill({ response: reply, json: { ...await reply.json(), note_taken: false } })
  })
  await page.getByTestId('ask-more').click()
  await page.getByTestId('ask-note').fill('先别删')
  await page.locator('[data-answer="stop"]').click()
  await expect(page.locator('.heed')).toContainText('补的那句没送到')
  await expect(page.locator('.heed')).not.toContainText('没能让它停下')
  expect(answers()).toEqual([{ choice: 'deny', note: '先别删', question_id: 'q-rm', then_stop: true }])
  // The host does both: nothing is left to be sent when the reply is here, or gets lost.
  await expect(page.getByTestId('composer-stop')).toHaveCount(0)
  expect(stops()).toEqual([])
})

test('refused with a word, and it did not stop: both are said', async ({ page }) => {
  mock.set('asking')
  await open(page)
  await notStopped(page, { note_taken: false, stopped: false })
  await page.getByTestId('ask-more').click()
  await page.getByTestId('ask-note').fill('先别删')
  await page.locator('[data-answer="stop"]').click()
  const said = page.locator('.heed')
  await expect(said).toContainText('补的那句没送到')
  await expect(said).toContainText('没能让它停下')
  // Whole, however many lines that takes.
  expect(await said.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(0)
})

test('two being stopped at once: neither waits for the other, nor can be stopped twice', async ({ page }) => {
  mock.set('working')
  await open(page)
  const reply = await replies(page)
  const held: Route[] = []
  // The host goes on putting away what the first one left behind.
  await page.route('**/stop', (route) => { held.push(route) })
  const first = mock.state.sessions.find((each) => each.id === 's-xiaodi')!.commission.id
  const stop = page.getByTestId('composer-stop')
  await stop.click()
  await expect(stop).toBeDisabled()
  await inHand(page, 'c-next')
  await expect(stop).toBeEnabled()
  await stop.click()
  await expect(stop).toBeDisabled()
  await expect.poll(() => held.map((route) => new URL(route.request().url()).pathname.split('/').at(-2))).toEqual([first, 'c-next'])
  // The first one's reply is not the second one's.
  await reply(held[0]!, { status: 'cancelled' })
  await expect(stop).toBeDisabled()
})

test('that it did not stop is said of what is in hand only: not beside a button that would stop the next thing', async ({ page }) => {
  mock.set('asking')
  await open(page)
  const reply = await replies(page)
  await notStopped(page, { note_taken: false, stopped: false })
  await page.getByTestId('ask-more').click()
  await page.getByTestId('ask-note').fill('先别删')
  await page.locator('[data-answer="stop"]').click()
  const said = page.locator('.heed')
  await expect(said).toContainText('没能让它停下')
  await inHand(page, 'c-next')
  // The word that did not arrive is still to be known.
  await expect(said).toContainText('补的那句没送到')
  await expect(said).not.toContainText('没能让它停下')
  // The same where stopping it failed, also when that comes back once something else is in hand.
  const held: Route[] = []
  await page.route('**/stop', (route) => { held.push(route) })
  const stop = page.getByTestId('composer-stop')
  await stop.click()
  await expect.poll(() => held.length).toBe(1)
  await held[0]!.abort()
  await expect(said).toContainText('没有回应')
  await stop.click()
  await expect(said).toHaveCount(0)
  await expect.poll(() => held.length).toBe(2)
  await inHand(page, 'c-after')
  await reply(held[1]!)
  await expect(said).toHaveCount(0)
  await expect(stop).toBeEnabled()
})

test('stuck, and taken up again under the same name: what is known of stopping it the first time is not said of the second', async ({ page }) => {
  mock.set('working')
  await open(page)
  const reply = await replies(page)
  const held: Route[] = []
  await page.route('**/stop', (route) => { held.push(route) })
  const said = page.locator('.heed')
  const stop = page.getByTestId('composer-stop')
  await stop.click()
  await expect.poll(() => held.length).toBe(1)
  await held[0]!.abort()
  await expect(said).toContainText('没有回应')
  const { id } = mock.state.sessions.find((each) => each.id === 's-xiaodi')!.commission
  // Asleep and awake again it is what was to be stopped, and was not.
  await inHand(page, id, 'resting')
  await inHand(page, id)
  await expect(said).toContainText('没有回应')
  // It did stop by itself: there is nothing left that goes on.
  await inHand(page, id, 'blocked')
  await expect(said).toHaveCount(0)
  await inHand(page, id)
  await expect(said).toHaveCount(0)
  // Nor when that comes back only once it is taken up again: and that one can be stopped.
  await stop.click()
  await expect.poll(() => held.length).toBe(2)
  await inHand(page, id, 'blocked')
  await inHand(page, id)
  await expect(stop).toBeEnabled()
  await reply(held[1]!)
  await expect(said).toHaveCount(0)
})

for (const first of ['row', 'reply'] as const) {
  test(`put down as stopped, and what works on it could not be closed: it says so and can be stopped once more, the ${first} first`, async ({ page }) => {
    mock.set('working')
    await open(page)
    const reply = await replies(page)
    const held: Route[] = []
    await page.route('**/stop', (route) => { held.push(route) })
    const said = page.locator('.heed')
    const stop = page.getByTestId('composer-stop')
    const { id } = mock.state.sessions.find((each) => each.id === 's-xiaodi')!.commission
    await stop.click()
    await expect.poll(() => held.length).toBe(1)
    const failed = () => reply(held[0]!, { detail: 'Internal Server Error' }, 500)
    if (first === 'reply') await failed()
    await inHand(page, id, 'cancelled')
    if (first === 'row') await failed()
    await expect(said).toContainText('出了点问题')
    await stop.click()
    await expect(said).toHaveCount(0)
    await expect(stop).toBeDisabled()
    await expect.poll(() => held.map((route) => new URL(route.request().url()).pathname.split('/').at(-2))).toEqual([id, id])
    await reply(held[1]!, { status: 'cancelled' })
    await expect(stop).toHaveCount(0)
    await expect(said).toHaveCount(0)
  })
  test(`refused, put down as stopped, and not closed: it says so and can be stopped once more, the ${first} first`, async ({ page }) => {
    mock.set('asking')
    await open(page)
    const reply = await replies(page)
    const held: Route[] = []
    await page.route('**/answer', (route) => { held.push(route) })
    const said = page.locator('.heed')
    const stop = page.getByTestId('composer-stop')
    const { id } = mock.state.sessions.find((each) => each.id === 's-xiaodi')!.commission
    await page.getByTestId('ask-more').click()
    await page.locator('[data-answer="stop"]').click()
    await expect.poll(() => held.length).toBe(1)
    const taken = () => reply(held[0]!, { success: true, stopped: false })
    if (first === 'reply') await taken()
    await inHand(page, id, 'cancelled')
    if (first === 'row') await taken()
    await expect(said).toContainText('没能让它停下')
    await expect(stop).toBeEnabled()
    // Of that one only.
    await inHand(page, 'c-next')
    await expect(said).toHaveCount(0)
    await inHand(page, 'c-next', 'cancelled')
    await expect(stop).toHaveCount(0)
  })
}

test('put down as stopped, and not closed: it can be stopped until the next thing is in hand, not only until one is sent', async ({ page }) => {
  mock.set('working')
  await open(page)
  const reply = await replies(page)
  await page.route('**/stop', async (route) => {
    await route.fetch()
    await route.fulfill({ status: 500, json: { detail: 'Internal Server Error' } })
  })
  const held: Route[] = []
  await page.route('**/commissions', (route) => { held.push(route) })
  const said = page.locator('.heed')
  const stop = page.getByTestId('composer-stop')
  const still = async () => {
    await expect(said).toContainText('出了点问题')
    await expect(stop).toBeEnabled()
  }
  await stop.click()
  await still()
  // The row has changed as well: what is sent now is a new thing to do, not a word in passing.
  await expect(field(page)).toHaveAttribute('placeholder', '给猫小弟交代一件事')
  await field(page).fill('那先贴标签')
  await field(page).press('Enter')
  await expect.poll(() => held.length).toBe(1)
  await reply(held[0]!)
  await expect(page.getByText('放回输入框')).toBeVisible()
  await still()
  await page.getByText('放回输入框').click()
  await field(page).press('Enter')
  await expect.poll(() => held.length).toBe(2)
  // Taken, and not in hand yet.
  await reply(held[1]!, { commission_id: 'c-next' })
  await still()
  await inHand(page, 'c-next')
  await expect(said).toHaveCount(0)
  await expect(stop).toBeEnabled()
})

test('that the next thing did not stop stays said when an answer to the one before arrives', async ({ page }) => {
  mock.set('asking')
  await open(page)
  const reply = await replies(page)
  const answered: Route[] = []
  await page.route('**/answer', (route) => { answered.push(route) })
  await page.route('**/stop', (route) => route.abort())
  await page.getByTestId('ask-main').click()
  await expect.poll(() => answered.length).toBe(1)
  await inHand(page, 'c-next')
  await page.getByTestId('composer-stop').click()
  const said = page.locator('.heed')
  await expect(said).toContainText('没有回应')
  await reply(answered[0]!, { success: true })
  await expect(said).toContainText('没有回应')
})

test('that it did not stop is said beside what was typed, when a question came meanwhile', async ({ page }) => {
  mock.set('asking')
  const { ask, commission } = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  await open(page)
  await inHand(page, commission.id)
  await field(page).fill('顺便把箱子')
  const held: Route[] = []
  await page.route('**/stop', (route) => { held.push(route) })
  await page.getByTestId('composer-stop').click()
  await expect.poll(() => held.length).toBe(1)
  await inHand(page, commission.id, 'waiting_user', ask)
  await expect(page.getByTestId('draft-kept')).toContainText('顺便把箱子')
  await held[0]!.abort()
  await expect(page.locator('.heed')).toContainText('没有回应')
  await expect(page.getByTestId('draft-kept')).toContainText('顺便把箱子')
})

test('a line after the last turn does not take its place: what can be done about it is still there', async ({ page }) => {
  mock.set('stuck')
  const list = mock.state.journals.get('s-xiaodi')!
  list.push({ type: 'compacted', id: 'after', cursor: 900, rev: 900, at: Date.now() / 1000, turn: null, commission: null, tokens_before: 9, summary: '摘要' })
  await open(page)
  await expect(page.locator('.note--compacted')).toBeVisible()
  await expect(page.getByTestId('turn-trouble')).toContainText('DeepSeek Harness')
  await expect(page.getByTestId('trouble-act')).toBeVisible()
})

test('left before its end was on the screen, a conversation is not taken for read', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  mock.set('long')
  Object.assign(mock.state.sessions.find((each) => each.id === 's-xiaodi')!, { unread: true, read_cursor: 1, cursor: 5000 })
  await open(page, 's-zhencha')
  const reads = () => mock.state.calls.filter((call) => call.path.endsWith('/s-xiaodi/read'))
  // There and away again within a frame of its being ready.
  await page.evaluate(async () => {
    const line = (id: string) => document.querySelector<HTMLElement>(`[data-session="${id}"]`)!
    line('s-xiaodi').click()
    await new Promise<void>((done) => {
      const watch = new MutationObserver(() => {
        if (!document.querySelector('.stream__inner:not(.is-drawn) .turn')) return
        watch.disconnect()
        line('s-zhencha').click()
        done()
      })
      watch.observe(document.body, { subtree: true, childList: true, attributes: true })
    })
  })
  await page.waitForTimeout(1_800)
  expect(reads()).toEqual([])
})

test('refused and to be stopped: it says so when it did not stop, and can be stopped still', async ({ page }) => {
  mock.set('asking')
  await open(page)
  // One that does not know the rest of it.
  await notStopped(page)
  await page.getByTestId('ask-more').click()
  await page.locator('[data-answer="stop"]').click()
  await expect(card(page)).toHaveCount(0)
  await expect(page.locator('.heed')).toContainText('没能让它停下')
  await page.getByTestId('composer-stop').click()
  await expect(page.locator('.heed')).toHaveCount(0)
  await expect.poll(stops).toEqual(['/console/commissions/c-2/stop'])
})

/** The host does what it is asked, once, and the reply to that is lost on its way. */
async function lost(page: Page, path: string) {
  await page.route(path, async (route) => { await route.fetch(); await route.abort() }, { times: 1 })
}

for (const [scene, path] of [['working', '/tell'], ['idle', '/commissions']] as const) {
  test(`what the host has, though its reply was lost, is said once, and not said to have gone nowhere: ${path}`, async ({ page }) => {
    mock.set(scene)
    await open(page)
    await lost(page, `**${path}`)
    const failed = page.waitForEvent('requestfailed', (request) => request.url().endsWith(path))
    await field(page).fill('先称厨房')
    await field(page).press('Enter')
    await failed
    const said = page.getByTestId('brief').filter({ hasText: '先称厨房' })
    await expect(said).toHaveCount(1)
    await expect(page.locator('.stream__lost')).toHaveCount(0)
    await expect(said).toHaveCount(1)
    expect(mock.state.calls.filter((call) => call.path.endsWith(path))).toHaveLength(1)
  })
}

test('refused and to be stopped, with the reply lost: it was this page, and it says that it did not stop', async ({ page }) => {
  mock.set('asking')
  await open(page)
  const elsewhere = await elsewhereSaid(page)
  mock.state.unstoppable = true
  await lost(page, '**/answer')
  await page.getByTestId('ask-more').click()
  await page.locator('[data-answer="stop"]').click()
  await expect(card(page)).toHaveCount(0)
  await expect(page.locator('.heed')).toContainText('没能让它停下')
  expect(await elsewhere()).toBe(false)
  expect(answers()).toHaveLength(1)
})

test('the same where nobody can say for a while: it is said once somebody can', async ({ page }) => {
  mock.set('asking')
  await open(page)
  const elsewhere = await elsewhereSaid(page)
  mock.state.unstoppable = true
  // As whoever stands before the host says that nothing came back from it.
  await page.route('**/answer', async (route) => { await route.fetch(); await route.fulfill({ status: 502, json: { detail: { code: 'agent_unreachable' } } }) }, { times: 1 })
  let tries = 0
  await page.route('**/settle', (route) => ((tries += 1) <= 4 ? route.abort() : route.continue()))
  await page.getByTestId('ask-more').click()
  await page.locator('[data-answer="stop"]').click()
  await expect(card(page)).toHaveCount(0)
  await expect(page.locator('.heed')).toContainText('没能让它停下', { timeout: 15_000 })
  expect(await elsewhere()).toBe(false)
  expect(tries).toBeGreaterThan(4)
})

test('answered twice, with the first reply lost: that it did not stop is said, whichever is heard of first', async ({ page }) => {
  mock.set('asking')
  await open(page)
  const elsewhere = await elsewhereSaid(page)
  mock.state.unstoppable = true
  const numbers: string[] = []
  let online = false
  await page.route('**/console/**', (route) => (online ? route.continue() : route.abort()))
  for (const each of mock.state.listeners) each.response.destroy()
  // The first gets through, and its reply does not; the second does not get there at all.
  await page.route('**/answer', async (route) => {
    numbers.push(route.request().postDataJSON().request)
    if (numbers.length === 1) await route.fetch()
    await route.abort()
  })
  await page.route('**/settle', async (route) => {
    if (!online) return route.abort()
    // Of the second first.
    if (route.request().url().includes(numbers[0]!)) await new Promise((next) => setTimeout(next, 600))
    return route.continue()
  })
  await page.getByTestId('ask-more').click()
  for (let time = 0; time < 2; time += 1) {
    await page.locator('[data-answer="stop"]').click()
    await expect.poll(() => numbers.length).toBe(time + 1)
    await expect(page.getByTestId('ask-main')).toBeEnabled({ timeout: 12_000 })
  }
  online = true
  await expect(page.locator('.heed')).toContainText('没能让它停下', { timeout: 12_000 })
  expect(await elsewhere()).toBe(false)
})

test('an answer that is known to have arrived late does not take away that it could not be stopped since', async ({ page }) => {
  mock.set('working')
  await open(page)
  await asksWhich(page)
  let online = false
  await page.route('**/console/**', (route) => (online ? route.continue() : route.abort()))
  for (const each of mock.state.listeners) each.response.destroy()
  await page.route('**/answer', async (route) => { await route.fetch(); await route.abort() })
  await card(page).locator('[data-option="厨房"]').click()
  await page.getByTestId('ask-main').click()
  await expect(page.getByTestId('ask-main')).toBeEnabled({ timeout: 12_000 })
  await page.getByTestId('ask-stop').click()
  await expect(page.locator('.heed')).toBeVisible()
  const why = await page.locator('.heed').innerText()
  const settled = page.waitForResponse('**/settle')
  online = true
  await settled
  await expect(card(page)).toHaveCount(0)
  await expect(page.locator('.heed')).toHaveText(why)
})

/** Whether it was said, for however short a while, that a question was answered elsewhere. */
async function elsewhereSaid(page: Page) {
  await page.evaluate(() => {
    const seen = window as unknown as { elsewhere: boolean }
    seen.elsewhere = false
    new MutationObserver(() => { seen.elsewhere ||= Boolean(document.querySelector('[data-testid="ask-elsewhere"]')) }).observe(document.body, { subtree: true, childList: true })
  })
  return () => page.evaluate(() => (window as unknown as { elsewhere: boolean }).elsewhere)
}
/** It asks which of two: nothing that could be refused. */
async function asksWhich(page: Page, id: string | null = 'q-which') {
  const row = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  await inHand(page, row.commission.id, 'waiting_user', { ...(id && { id }), kind: 'questions', questions: [{ id: 'which', question: '先搬哪一批？', options: [{ value: '厨房', label: '厨房' }, { value: '书房', label: '书房' }] }] })
  await expect(card(page)).toContainText('先搬哪一批？')
  return row.commission.id as string
}
for (const first of ['row', 'reply'] as const) {
  test(`a question let go of by the cross: the work stops, nothing is answered, and it was not answered elsewhere, the ${first} first`, async ({ page }) => {
    mock.set('working')
    await open(page)
    const id = await asksWhich(page)
    const reply = await replies(page)
    const held: Route[] = []
    await page.route('**/stop', (route) => { held.push(route) })
    const said = await elsewhereSaid(page)
    await page.getByTestId('ask-stop').click()
    await expect(page.getByTestId('ask-stop')).toBeDisabled()
    await expect.poll(() => held.map((route) => new URL(route.request().url()).pathname)).toEqual([expect.stringContaining(`/console/commissions/${id}/stop`)])
    if (first === 'reply') await reply(held[0]!, { status: 'cancelled' })
    else await inHand(page, id, 'cancelled')
    await expect(card(page)).toHaveCount(0)
    if (first === 'reply') await inHand(page, id, 'cancelled')
    else await reply(held[0]!, { status: 'cancelled' })
    await expect(field(page)).toBeVisible()
    await expect(page.getByTestId('composer-stop')).toHaveCount(0)
    expect(await said()).toBe(false)
    expect(answers()).toEqual([])
  })
}

test('a question let go of by the cross, and it could not be stopped: the question stays, and can be answered or stopped', async ({ page }) => {
  mock.set('working')
  await open(page)
  await asksWhich(page)
  await page.route('**/stop', (route) => route.abort())
  await page.getByTestId('ask-stop').click()
  await expect(page.locator('.heed')).toContainText('没有回应')
  await expect(page.getByTestId('ask-stop')).toBeEnabled()
  await expect(card(page).locator('[data-option="厨房"]')).toBeEnabled()
})

test('a stop by the cross that is confirmed late does not bring back the next question, which was answered as well', async ({ page }) => {
  mock.set('working')
  await open(page)
  await asksWhich(page)
  const reply = await replies(page)
  const stopping: Route[] = []
  const answering: Route[] = []
  await page.route('**/stop', (route) => { stopping.push(route) })
  await page.route('**/answer', (route) => { answering.push(route) })
  await page.getByTestId('ask-stop').click()
  await expect.poll(() => stopping.length).toBe(1)
  // Stopped, and the next thing in hand asks as well, before the host says so.
  await inHand(page, 'c-next', 'waiting_user', { id: 'q-next', kind: 'questions', questions: [{ id: 'when', question: '什么时候搬？', options: [{ value: '今天', label: '今天' }, { value: '明天', label: '明天' }] }] })
  await expect(card(page)).toContainText('什么时候搬？')
  await card(page).locator('[data-option="今天"]').click()
  await page.getByTestId('ask-main').click()
  await expect.poll(() => answering.length).toBe(1)
  await reply(answering[0]!, { success: true })
  // The row still has it.
  await expect(card(page)).toHaveCount(0)
  await reply(stopping[0]!, { status: 'cancelled' })
  await expect(card(page)).toHaveCount(0)
  await expect(field(page)).toBeVisible()
})

test('put down as stopped, and not closed, the reply first: the question was not answered elsewhere, and it can be stopped again', async ({ page }) => {
  mock.set('working')
  await open(page)
  const id = await asksWhich(page)
  const reply = await replies(page)
  const said = await elsewhereSaid(page)
  const held: Route[] = []
  await page.route('**/stop', (route) => { held.push(route) })
  await page.getByTestId('ask-stop').click()
  await expect.poll(() => held.length).toBe(1)
  await reply(held[0]!, { detail: 'the familiar could not be closed' }, 500)
  await expect(card(page)).toBeVisible()
  await inHand(page, id, 'cancelled')
  await expect(page.getByTestId('composer-stop')).toBeEnabled()
  await expect(page.locator('.heed')).toBeVisible()
  expect(await said()).toBe(false)
})

/** What becomes of the row, the host saying nothing of the question itself. A question without a number is known by nothing else. */
const GONE = [
  { how: 'the work goes on', id: 'q-which', then: ['c-2', 'working'], elsewhere: true },
  { how: 'stopped from elsewhere', id: 'q-which', then: ['c-2', 'cancelled'], elsewhere: false },
  { how: 'stopped from elsewhere, without a number', id: null, then: ['c-2', 'cancelled'], elsewhere: false },
  { how: 'something else is in hand', id: 'q-which', then: ['c-next', 'working'], elsewhere: false },
] as const
for (const { how, id, then: [work, status], elsewhere } of GONE) {
  test(`a question that is gone is said to be answered elsewhere only where it may have been: ${how}`, async ({ page }) => {
    mock.set('working')
    await open(page)
    expect(await asksWhich(page, id)).toBe('c-2')
    const said = await elsewhereSaid(page)
    await inHand(page, work, status)
    await expect(card(page)).toHaveCount(0)
    expect(await said()).toBe(elsewhere)
  })
}

test('the cross pressed twice, and the next thing in hand asks in between: that one is not stopped unseen', async ({ page }) => {
  mock.set('working')
  await open(page)
  const id = await asksWhich(page)
  const reply = await replies(page)
  const held: Route[] = []
  await page.route('**/stop', (route) => { held.push(route) })
  // The second press, as soon as the next card is there.
  await page.evaluate(() => {
    const seen = window as unknown as { heldBack: boolean | null }
    seen.heldBack = null
    new MutationObserver(() => {
      const next = document.querySelector('[data-testid="ask-card"]')
      if (seen.heldBack !== null || !next?.textContent?.includes('什么时候搬？')) return
      const cross = next.querySelector<HTMLButtonElement>('[data-testid="ask-stop"]')!
      seen.heldBack = cross.disabled
      cross.click()
    }).observe(document.body, { subtree: true, childList: true, characterData: true })
  })
  await page.getByTestId('ask-stop').click()
  await expect.poll(() => held.length).toBe(1)
  await inHand(page, 'c-next', 'waiting_user', { id: 'q-next', kind: 'questions', questions: [{ id: 'when', question: '什么时候搬？', options: [{ value: '今天', label: '今天' }, { value: '明天', label: '明天' }] }] })
  await reply(held[0]!, { status: 'cancelled' })
  expect(await page.evaluate(() => (window as unknown as { heldBack: boolean | null }).heldBack)).toBe(true)
  // Not for long.
  await expect(page.getByTestId('ask-stop')).toBeEnabled()
  expect(held.map((route) => new URL(route.request().url()).pathname)).toEqual([expect.stringContaining(`/console/commissions/${id}/stop`)])
})

test('asked for leave, there is no cross: refusing can stop it', async ({ page }) => {
  mock.set('asking')
  await open(page)
  await expect(card(page)).toBeVisible()
  await expect(page.getByTestId('ask-stop')).toHaveCount(0)
})

test('a word in passing does not answer a question that was not on the screen yet', async ({ page }) => {
  mock.set('asking')
  const row = structuredClone(mock.state.sessions[0])
  mock.state.sessions[0] = { ...row, state: 'working', ask: null, commission: { ...row.commission, status: 'working' } }
  await open(page)
  // Asked by now: only this window does not know.
  mock.state.sessions[0] = row
  await field(page).fill('顺便把箱子贴上标签')
  await field(page).press('Enter')
  await expect(page.getByText('放回输入框')).toBeVisible()
  await page.getByText('放回输入框').click()
  await expect(field(page)).toHaveValue('顺便把箱子贴上标签')
  expect(answers()).toEqual([])
})

test('that it could not be stopped is said until something else is sent', async ({ page }) => {
  mock.set('working')
  await open(page)
  await page.route('**/stop', (route) => route.abort())
  await page.getByTestId('composer-stop').click()
  await expect(page.locator('.heed')).toBeVisible()
  await field(page).fill('先别碰书')
  await field(page).press('Enter')
  await expect(page.locator('.heed')).toHaveCount(0)
})

/** As the host writes it: into the journal first, then pushed. */
function write(entry: Record<string, unknown>) {
  const list = mock.state.journals.get('s-xiaodi')!
  const at = list.findIndex((each) => each.id === entry.id)
  mock.state.cursor += 1
  const made = { at: Date.now() / 1000, commission: 'c-q', cursor: at >= 0 ? list[at]!.cursor : mock.state.cursor, ...entry, rev: mock.state.cursor }
  if (at >= 0) list[at] = made
  else list.push(made)
  mock.push('item', { session: 's-xiaodi', entry: made })
  return made
}
const begins = (id: string, cursor: number) => write({ type: 'turn', id, turn: id, cursor, ended_at: null, end: null, usage: { requests: 0, tokens: 0 } })

test('a word to one that waits for its turn stays on the screen, and is there once when that begins', async ({ page }) => {
  await open(page)
  await inHand(page, 'c-q', 'working')
  const said = scroller(page).getByText('先称厨房那几箱', { exact: true })
  let row: Record<string, unknown> = {}
  await page.route('**/commissions/c-q/tell', async (route) => {
    row = write({ type: 'brief', id: 'c-q:2', turn: null, from: 'user', human: true, text: route.request().postDataJSON().text })
    await expect(page.locator('.turn[data-turn="between:c-q:2"]')).toHaveCount(1)
    await route.fulfill({ json: { success: true } })
  })
  await field(page).fill('先称厨房那几箱')
  await field(page).press('Enter')
  await expect(page.locator('.turn[data-turn="between:c-q:2"]').getByTestId('brief')).toContainText('先称厨房那几箱')
  await expect(said).toHaveCount(1)
  begins('c-q/3', row.cursor as number)
  write({ ...row, turn: 'c-q/3' })
  await expect(page.locator('.turn[data-turn="c-q/3"]').getByText('先称厨房那几箱')).toBeVisible()
  await expect(said).toHaveCount(1)
})

test('what a helper brought back between two turns is not there twice once the next one has it', async ({ page }) => {
  await open(page)
  const back = write({ type: 'notice', id: 'c-q:5', turn: null, code: 'child_result', level: 'info', params: { name: '称箱猫', status: 'done' }, detail: '厨房 8 箱' })
  await expect(page.locator('[data-notice="child_result"]')).toHaveCount(1)
  begins('c-q/6', back.cursor)
  write({ ...back, turn: 'c-q/6' })
  await expect(page.locator('.turn[data-turn="c-q/6"] [data-notice="child_result"]')).toHaveCount(1)
  await expect(page.locator('[data-notice="child_result"]')).toHaveCount(1)
})

/** Handed to it and put into the queue, with something said to it since. */
function queue(...said: string[]) {
  const row = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  write({ type: 'brief', id: 'c-q:1', turn: null, from: 'user', human: true, given: true, text: '把厨房再称一遍' })
  write({ type: 'notice', id: 'c-q:2', turn: null, code: 'queued', level: 'info' })
  said.forEach((text, at) => write({ type: 'brief', id: `c-q:${3 + at}`, turn: null, from: 'user', human: true, unheard: true, text }))
  Object.assign(row, { state: 'working', commission: { ...row.commission, id: 'c-q', status: 'queued', run: 9 }, rev: mock.state.cursor += 1 })
  mock.push('sessions', { sessions: [row] })
  return row
}

test('what waits in the queue says so under itself, and goes back into the input at a press: a word, or all of it', async ({ page }) => {
  await open(page)
  const row = queue('先称米和面', '再称锅和碗')
  const waits = page.getByTestId('brief-queued')
  await expect(waits).toHaveText(['在排队放回输入框', '在排队放回输入框', '在排队放回输入框'])
  // Said there and nowhere else.
  await expect(page.locator('[data-notice="queued"]')).toHaveCount(0)
  await waits.nth(1).getByRole('button').click()
  await expect(field(page)).toHaveValue('先称米和面')
  await expect(field(page)).toBeFocused()
  await expect(scroller(page).getByText('先称米和面')).toHaveCount(0)
  await expect(waits).toHaveCount(2)
  await field(page).fill('')
  await waits.nth(0).getByRole('button').click()
  await expect(field(page)).toHaveValue('把厨房再称一遍\n再称锅和碗')
  await expect(waits).toHaveCount(0)
  await expect(scroller(page).getByText('把厨房再称一遍')).toHaveCount(0)
  await expect(page.getByTestId('composer-stop')).toHaveCount(0)
  expect(mock.state.calls.filter((call) => call.path.endsWith('/take-back')).map((call) => call.body)).toEqual([{ entry: 'c-q:3' }, { run: 9 }])
  // Being started, it waits no more, though nothing of it is there yet; and what is refused stays, and is told why.
  await field(page).fill('')
  queue('先称米和面')
  await expect(waits).toHaveCount(2)
  await page.route('**/take-back', (route) => route.fulfill({ status: 409, json: { detail: { code: 'begun' } } }))
  await waits.nth(1).getByRole('button').click()
  await expect(page.locator('.heed')).toContainText('它已经开始办了，收不回来')
  await expect(page.locator('.heed')).toHaveClass(/is-bad/)
  await page.getByTestId('heed-close').click()
  await expect(page.locator('.heed')).toHaveCount(0)
  await expect(field(page)).toHaveValue('')
  Object.assign(row, { commission: { ...row.commission, status: 'working' }, rev: mock.state.cursor += 1 })
  mock.push('sessions', { sessions: [row] })
  await expect(waits).toHaveCount(0)
  await expect(scroller(page).getByText('把厨房再称一遍')).toHaveCount(1)
})

test('what is said to one at work says so under itself until it is heard, and goes back into the input at a press until then', async ({ page }) => {
  await open(page)
  const row = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  Object.assign(row, { state: 'working', commission: { ...row.commission, id: 'c-w', status: 'working', run: 9 }, rev: mock.state.cursor += 1 })
  mock.push('sessions', { sessions: [row] })
  const within = { turn: 'c-w/1', commission: 'c-w' }
  const word = (seq: number, text: string, more: object = {}) => write({ type: 'brief', id: `c-w:${seq}`, ...within, from: 'user', human: true, text, ...more })
  write({ type: 'turn', id: 'c-w/1', ...within, ended_at: null, end: null })
  word(2, '把厨房再称一遍', { given: true })
  write({ type: 'reply', id: 'c-w:3', ...within, text: '在称了' })
  const first = word(4, '先称米和面', { unheard: true })
  word(5, '再称锅和碗', { unheard: true })
  const lines = page.getByTestId('brief-unheard')
  await expect(lines).toHaveText(['还没听到放回输入框', '还没听到放回输入框'])
  await lines.nth(1).getByRole('button').click()
  await expect(field(page)).toHaveValue('再称锅和碗')
  await expect(field(page)).toBeFocused()
  await expect(scroller(page).getByText('再称锅和碗')).toHaveCount(0)
  await expect(lines).toHaveCount(1)
  // It does not have it, but is told it all the same: it stays, and why is said.
  await field(page).fill('')
  await page.route('**/take-back', (route) => route.fulfill({ status: 409, json: { detail: { code: 'kept' } } }))
  await lines.first().getByRole('button').click()
  await expect(page.locator('.heed')).toContainText('这句收不回，它会照常听到')
  // Nothing went wrong with that, and what stands under the input stays there.
  await expect(page.locator('.heed')).not.toHaveClass(/is-bad/)
  await expect(page.getByTestId('under-kind')).toBeVisible()
  await expect(field(page)).toHaveValue('')
  await expect(lines).toHaveCount(1)
  // It heard it: that is told, and there is nothing to press any more.
  write({ ...first, unheard: undefined })
  await expect(lines).toHaveCount(0)
  await expect(scroller(page).getByText('先称米和面')).toHaveCount(1)
  // A page that is opened now never hears of what was taken back.
  await page.reload()
  await expect(scroller(page).getByText('先称米和面')).toHaveCount(1)
  await expect(scroller(page).getByText('再称锅和碗')).toHaveCount(0)
  expect(mock.state.calls.filter((call) => call.path.endsWith('/take-back')).map((call) => call.body)).toEqual([{ entry: 'c-w:5' }])
})

test('what nobody can say yet of a word that is wanted back is told, also once the page was left and come back to; it is in the input as soon as somebody can', async ({ page }) => {
  await open(page)
  queue('先称米和面')
  const waits = page.getByTestId('brief-queued')
  const bad = page.locator('.heed')
  // Taken back, and the answer to that is lost; and nobody can be asked.
  await page.route('**/take-back', async (route) => {
    await route.fetch()
    await route.abort()
  })
  const record = /\/console\/commissions\/c-q(\/events)?(\?|$)/
  await page.route(record, (route) => route.abort())
  await waits.nth(1).getByRole('button').click()
  await expect(bad).toBeVisible()
  await expect(field(page)).toHaveValue('')
  const other = page.locator('.rail [data-session]:not([data-session="s-xiaodi"])').first()
  await other.click()
  await expect(bad).toHaveCount(0)
  await page.locator('[data-session="s-xiaodi"]').click()
  await expect(bad).toBeVisible()
  await page.unroute(record)
  await expect(field(page)).toHaveValue('先称米和面')
  await expect(bad).toHaveCount(0)
  await expect(waits).toHaveCount(1)
})

/**
 * A word that is wanted back may come into the input at any time. How that is then (`own`: what the user has in it), and what is done
 * next: whatever that is, both are there whole, and what the user had no time to see is not sent.
 */
const [OWN, BACK, NEXT] = ['看书房', '先称米和面', '再称锅和碗']
type Input = 'empty' | 'typed in' | 'gone on with in its midst' | 'partly selected' | 'having a word composed' | 'left alone' | 'loaded anew' | 'of another session'
/** This one, or another one: always the same, wherever in the list it stands by now. */
const rail = (page: Page, mine: boolean) => page.locator(`.rail [data-session="${mine ? 's-xiaodi' : mock.state.sessions.find((each) => each.id !== 's-xiaodi')!.id}"]`)
/** Done once the word is back. `press`: at once, when the input has it. */
const breath = (page: Page, press?: 'button' | 'Enter') => page.evaluate(([word, how]) => new Promise<void>((resolve) => {
  const look = () => {
    const input = document.querySelector<HTMLTextAreaElement>('[data-testid="composer-field"]')!
    if (!(how ? input.value : sessionStorage.getItem('neko-agency-drafts') ?? '').includes(word!)) return void setTimeout(look, 5)
    if (how === 'button') document.querySelector<HTMLElement>('[data-testid="composer-send"]')!.click()
    if (how === 'Enter') input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    resolve()
  }
  look()
}), [BACK, press] as const)
async function comes(page: Page, input: Input) {
  await open(page)
  queue(BACK, NEXT)
  await page.route('**/take-back', async (route) => {
    await route.fetch()
    await route.abort()
  })
  const record = /\/console\/commissions\/c-q(\/events)?(\?|$)/
  await page.route(record, (route) => route.abort())
  await page.getByTestId('brief-queued').nth(1).getByRole('button').click()
  await expect(page.locator('.heed')).toBeVisible()
  const keys = await page.context().newCDPSession(page)
  if (input === 'having a word composed') {
    await field(page).pressSequentially('看')
    await keys.send('Input.imeSetComposition', { text: '书房', selectionStart: 2, selectionEnd: 2 })
  } else if (input === 'empty') await field(page).focus()
  else await field(page).pressSequentially(OWN)
  if (input === 'gone on with in its midst') await page.keyboard.press('ArrowLeft')
  if (input === 'partly selected') await page.keyboard.press('Shift+ArrowLeft')
  if (input === 'left alone') await field(page).blur()
  if (input === 'of another session') {
    await rail(page, false).click()
    await expect(field(page)).toHaveValue('')
  }
  if (input === 'loaded anew') {
    await page.reload()
    await expect(field(page)).toHaveValue(OWN)
    await expect.poll(() => [...mock.state.listeners].some((each) => each.sessions.includes('s-xiaodi'))).toBe(true)
  }
  await page.unroute(record)
  return {
    pick: () => keys.send('Input.insertText', { text: '书房' }),
    /** Something happens, and it is looked up at once. Then, in the same breath: `press`, by what the page has of it. */
    async back(press?: 'button' | 'Enter') {
      const done = breath(page, press)
      mock.push('removed', { session: 's-xiaodi' })
      await done
    },
  }
}
const told = () => mock.state.calls.filter((call) => call.path.endsWith('/tell')).map((call) => call.body.text)
/** Past the time in which nobody can have seen what just came. */
const seen = (page: Page) => page.waitForTimeout(700)

for (const [input, then] of [
  ['empty', `${BACK}去`],
  ['typed in', `看书房去\n${BACK}`],
  ['gone on with in its midst', `看书去房\n${BACK}`],
  ['partly selected', `看书去\n${BACK}`],
  ['having a word composed', `看书房去\n${BACK}`],
  ['left alone', `看书房\n${BACK}去`],
  ['loaded anew', `看书房\n${BACK}去`],
] as [Input, string][]) {
  test(`a word comes back into the input, ${input}: what is written next goes where the user was, and all of it is there after they were elsewhere`, async ({ page }) => {
    const { pick, back } = await comes(page, input)
    await back()
    if (input === 'having a word composed') await pick()
    await field(page).focus()
    await page.keyboard.type('去')
    await expect(field(page)).toHaveValue(then)
    await rail(page, false).click()
    await expect(field(page)).toHaveValue('')
    await rail(page, true).click()
    await expect(field(page)).toHaveValue(then)
  })
}
for (const [input, sent] of [
  ['empty', []], ['typed in', ['看书房']], ['gone on with in its midst', ['看书房']], ['partly selected', ['看书房']], ['having a word composed', ['看书房']], ['left alone', ['看书房']], ['loaded anew', ['看书房']],
] as [Input, string[]][]) {
  for (const how of ['button', 'Enter'] as const) {
    if (how === 'Enter' && input === 'left alone') continue
    test(`a word comes back into the input, ${input}: sent in the same breath (${how}), it stays, and is whole; once it was there to be seen it goes`, async ({ page }) => {
      const { pick, back } = await comes(page, input)
      if (input === 'having a word composed') {
        await back()
        // Pressed, the button ends the word itself.
        if (how === 'button') await page.getByTestId('composer-send').click()
        else {
          await pick()
          await page.keyboard.press('Enter')
        }
      } else await back(how)
      await expect.poll(told).toEqual(sent)
      await expect(field(page)).toHaveValue(BACK)
      await field(page).focus()
      await page.keyboard.type('去')
      await expect(field(page)).toHaveValue(`${BACK}去`)
      await seen(page)
      await page.keyboard.press('Enter')
      await expect.poll(told).toEqual([...sent, `${BACK}去`])
      await expect(field(page)).toHaveValue('')
    })
  }
}
for (const input of ['empty', 'typed in', 'gone on with in its midst', 'partly selected', 'having a word composed', 'left alone', 'loaded anew'] as Input[]) {
  test(`a word comes back into the input, ${input}: and another after it, and what is there to be seen is sent whole`, async ({ page }) => {
    const { back } = await comes(page, input)
    await back()
    await page.getByTestId('brief-queued').nth(1).getByRole('button').click()
    const all = [input === 'empty' ? '' : '看书房', BACK, NEXT].filter(Boolean).join('\n')
    await expect(field(page)).toHaveValue(all)
    await expect(field(page)).toBeFocused()
    await seen(page)
    await page.keyboard.press('Enter')
    await expect.poll(told).toEqual([all])
  })
}
for (const wrote of [false, true]) {
  test(`a word comes back into the input as soon as the host says so: ${wrote ? 'the user wrote on meanwhile, and what they send at once is that alone' : 'waited for, it can be sent at once'}`, async ({ page }) => {
    await open(page)
    queue(BACK)
    let answer = () => {}
    const slow = new Promise<void>((done) => { answer = done })
    await page.route('**/take-back', async (route) => {
      const response = await route.fetch()
      await slow
      await route.fulfill({ response })
    })
    await page.getByTestId('brief-queued').nth(1).getByRole('button').click()
    if (wrote) await field(page).pressSequentially(OWN)
    answer()
    if (wrote) await breath(page, 'Enter')
    else {
      await expect(field(page)).toBeFocused()
      await page.keyboard.press('Enter')
    }
    await expect.poll(told).toEqual([wrote ? OWN : BACK])
    await expect(field(page)).toHaveValue(wrote ? BACK : '')
  })
}
test('a word comes back into the input of another session: nothing of it is where the user writes, and it is there as they come back', async ({ page }) => {
  const { back } = await comes(page, 'of another session')
  await field(page).pressSequentially('去')
  await back()
  await page.keyboard.type('看')
  await expect(field(page)).toHaveValue('去看')
  await rail(page, true).click()
  await expect(field(page)).toHaveValue(`看书房\n${BACK}`)
  await rail(page, false).click()
  await expect(field(page)).toHaveValue('去看')
})
test('a word comes back into the input, having a word composed: left in the midst of that, nothing of the two is lost', async ({ page }) => {
  const { back } = await comes(page, 'having a word composed')
  await back()
  await rail(page, false).click()
  await expect(field(page)).toHaveValue('')
  await rail(page, true).click()
  await expect(field(page)).toHaveValue(`看书房\n${BACK}`)
})

test('a double click takes back the one word it is on, and not what is under the pointer once that is gone', async ({ page }) => {
  await open(page)
  queue('先称米和面')
  const waits = page.getByTestId('brief-queued')
  await expect(waits).toHaveCount(2)
  await waits.nth(1).getByRole('button').click()
  await expect(waits).toHaveCount(1)
  // What stood above it has moved, often right under the pointer. It is put there, wherever that came to be.
  await expect(waits.getByRole('button')).toBeEnabled()
  await waits.getByRole('button').hover()
  const again = page.waitForRequest((request) => request.url().endsWith('/take-back'), { timeout: 600 }).then(() => true, () => false)
  await page.mouse.down({ clickCount: 2 })
  await page.mouse.up({ clickCount: 2 })
  expect(await again).toBe(false)
  await expect(field(page)).toHaveValue('先称米和面')
  await expect(waits).toHaveCount(1)
  expect(mock.state.calls.filter((call) => call.path.endsWith('/take-back')).map((call) => call.body)).toEqual([{ entry: 'c-q:3' }])
})

/** Started, and nothing is heard of its familiar yet: no turn of it, and it is in no queue. */
function start(from: 'user' | 'character', text: string) {
  const row = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  Object.assign(row, { state: 'working', commission: { ...row.commission, id: 'c-q', title: '标题', status: 'working', run: 9 }, rev: mock.state.cursor += 1 })
  mock.push('sessions', { sessions: [row] })
  write({ type: 'brief', id: 'c-q:1', turn: null, from, human: from === 'user', given: true, text })
}
for (const from of ['character', 'user'] as const) {
  test(`what it was given is there from when it is started, before its familiar says anything, also loaded anew (${from})`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 })
    await open(page)
    start(from, '把厨房再称一遍')
    const there = async () => {
      await expect(scroller(page).locator('.brief', { hasText: '把厨房再称一遍' })).toHaveCount(1)
      await expect(page.getByTestId('board-task').locator('.cards__told')).toHaveText('把厨房再称一遍')
      // It is not in the queue: it cannot be taken back as if nobody had it.
      await expect(page.getByTestId('brief-queued')).toHaveCount(0)
    }
    await there()
    await page.reload()
    await there()
    begins('c-q/1', mock.state.cursor + 1)
    write({ type: 'brief', id: 'c-q:1', turn: 'c-q/1', from, human: from === 'user', given: true, text: '把厨房再称一遍' })
    await expect(page.locator('.turn[data-turn="c-q/1"]')).toContainText('把厨房再称一遍')
    await there()
  })
}
test('what is added before its familiar says anything stays there as the host writes it down', async ({ page }) => {
  await open(page)
  start('character', '把厨房再称一遍')
  const added = (turn: string | null) => write({ type: 'brief', id: 'c-q:7', turn, from: 'user', human: true, text: '先称米和面' })
  await page.route('**/tell', async (route) => {
    added(null)
    await route.fulfill({ json: { success: true } })
  })
  await field(page).fill('先称米和面')
  await field(page).press('Enter')
  const word = scroller(page).locator('.brief', { hasText: '先称米和面' })
  // Shown by the window itself until it is written down, and by the journal from there on.
  await expect(page.locator('.turn .brief', { hasText: '先称米和面' })).toHaveCount(1)
  await expect(word).toHaveCount(1)
  begins('c-q/1', mock.state.cursor + 1)
  added('c-q/1')
  await expect(page.locator('.turn[data-turn="c-q/1"]')).toContainText('先称米和面')
  await expect(word).toHaveCount(1)
})

test('taken back as another run of it is in hand by now, all of it stays where it is', async ({ page }) => {
  await open(page)
  const row = queue('先称米和面')
  row.commission!.run = 10
  await page.getByTestId('brief-queued').first().getByRole('button').click()
  await expect(page.locator('.heed')).toBeVisible()
  await expect(field(page)).toHaveValue('')
  await expect(page.getByTestId('brief-queued')).toHaveCount(2)
  expect(mock.state.journals.get('s-xiaodi')!.filter((each) => each.commission === 'c-q')).toHaveLength(3)
})

test('taken back from the queue and not closed, it says so and can be stopped once more; the words are back all the same', async ({ page }) => {
  await open(page)
  const row = queue('先称米和面')
  await page.route('**/take-back', async (route) => {
    // The host writes that it is stopped before it closes what works on it.
    Object.assign(row, { state: 'idle', commission: { ...row.commission, status: 'cancelled' }, rev: mock.state.cursor += 1 })
    mock.push('sessions', { sessions: [row] })
    await route.fulfill({ status: 500, json: { detail: { code: 'stop_unclosed', status: 'cancelled' } } })
  })
  await page.getByTestId('brief-queued').first().getByRole('button').click()
  await expect(page.locator('.heed')).toContainText('还有没关掉的')
  await expect(field(page)).toHaveValue('把厨房再称一遍\n先称米和面')
  await expect(page.getByTestId('composer-stop')).toBeEnabled()
  await page.getByTestId('composer-stop').click()
  await expect(page.getByTestId('composer-stop')).toHaveCount(0)
  await expect(page.locator('.heed')).toHaveCount(0)
  expect(mock.state.calls.filter((call) => call.path.endsWith('/stop')).map((call) => call.body)).toEqual([{ run: 9 }])
})

for (const [run, told] of [[12, true], [9, false]] as const) {
  test(`what was taken back and could not be stopped is told where that is in hand, not of a run after it (${run})`, async ({ page }) => {
    await open(page)
    const row = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
    const stands = (more: object) => {
      Object.assign(row, { ...more, rev: mock.state.cursor += 1 })
      mock.push('sessions', { sessions: [row] })
    }
    stands({ state: 'idle', ask: null, commission: { ...row.commission, status: 'done' } })
    let answer!: () => void
    const late = new Promise<void>((done) => { answer = done })
    await page.route('**/sessions/s-xiaodi/commissions', async (route) => {
      await late
      await route.fulfill({ json: { success: true, commission_id: 'c-late', run } })
    })
    const asked: unknown[] = []
    await page.route('**/take-back', async (route) => { asked.push(route.request().postDataJSON()); await route.abort() })
    await field(page).fill('排一下')
    await field(page).press('Enter')
    await page.getByTestId('sent-going').getByRole('button').click()
    // Heard of so late that it is at its second run by then.
    stands({ state: 'working', commission: { ...row.commission, id: 'c-late', status: 'working', run: 12 } })
    await expect(page.getByTestId('composer-stop')).toBeEnabled()
    const failed = page.waitForEvent('requestfailed', (request) => request.url().endsWith('/take-back'))
    answer()
    await failed
    expect(asked).toEqual([{ run, seen: expect.any(Number), own: expect.any(Array) }])
    // The page has it by then, and has drawn what comes of it.
    await page.evaluate(() => new Promise((done) => setTimeout(() => requestAnimationFrame(done), 50)))
    await expect(page.locator('.heed')).toHaveCount(told ? 1 : 0)
  })
}

test('a picture that was handed over stands by itself, and opens beside the conversation, whichever turn it is of', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await open(page)
  const picture = (id: string, name: string) => ({ id, name, mime: 'image/webp', bytes: 48213 })
  for (const [id, commission, made] of [['c-a/1', 'c-a', [picture('a0', '动线.webp'), picture('a1', '玄关.webp')]], ['c-b/1', 'c-b', [{ id: 'b0', name: '搬家合同.pdf', mime: 'application/pdf', bytes: 1_250_000 }]]] as const) {
    write({ type: 'turn', id, turn: id, commission, ended_at: Date.now() / 1000, end: 'done', usage: { requests: 1, tokens: 9 } })
    write({ type: 'brief', id: `${commission}:2`, turn: id, commission, from: 'user', human: true, text: `画图 ${commission}` })
    write({ type: 'report', id: `${commission}:3`, turn: id, commission, status: 'done', text: '画好了', artifacts: made })
  }
  const first = page.locator('.turn[data-turn="c-a/1"]').getByTestId('turn-made')
  await expect(first.locator('img')).toHaveCount(2)
  await expect(first).toHaveText('')
  await expect(page.locator('.turn[data-turn="c-b/1"]').getByTestId('turn-made')).toHaveText('搬家合同.pdfPDF · 1.2 MB')
  await first.getByRole('button').nth(1).click()
  const beside = page.getByTestId('overview')
  await expect(beside).toHaveAttribute('data-panel', 'made')
  await expect(beside.locator('[data-made]')).toHaveText(['动线.webp', '玄关.webp'])
  await expect(beside.locator('[data-made="a1"] img')).toBeInViewport()
  await expect(beside.locator('[data-made="a1"] a')).toHaveAttribute('href', /\/commissions\/c-a\/artifacts\/a1\/content$/)
  // The keys go with it: they lead back from there.
  await expect(page.getByTestId('overview-back')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(beside).not.toHaveAttribute('data-panel')
  // Put away before, it is there for that.
  await page.setViewportSize({ width: 1100, height: 900 })
  await expect(beside).toHaveCount(0)
  await first.getByRole('button').first().click()
  await expect(beside.locator('[data-made="a0"] img')).toBeVisible()
  await expect(page.getByTestId('overview-back')).toBeFocused()
})

test('a file that was handed over opens beside the conversation, with all the height there is, and one after the other', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await open(page)
  const DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
  const made = [{ id: 'f0', name: '搬家合同.pdf', mime: 'application/pdf', bytes: 1_250_000 }, { id: 'f1', name: '物品清单（按房间，标了易碎和大件，给搬家公司看的那一版）.docx', mime: DOCX, bytes: 86_400 }, { id: 'f2', name: '费用.csv', mime: 'text/csv', bytes: 900 }, { id: 'f3', name: '原图.zip', mime: 'application/zip', bytes: 9_000_000 }]
  mock.state.files.set('f0', { kind: 'pdf' })
  mock.state.files.set('f1', { kind: 'document', truncated: false, blocks: [{ type: 'heading', level: 1, runs: [{ text: '物品清单' }] }, ...Array.from({ length: 60 }, (_, at) => ({ type: 'paragraph', runs: [{ text: `第 ${at + 1} 箱` }] }))] })
  mock.state.files.set('f2', { kind: 'sheets', truncated: false, sheets: [{ name: '', truncated: false, rows: [Array.from({ length: 30 }, (_, at) => `第 ${at + 1} 列`), [{ text: '1,280.00', number: true }]] }] })
  mock.state.files.set('f3', { kind: 'closed', why: 'kind' })
  write({ type: 'turn', id: 'c-f/1', turn: 'c-f/1', commission: 'c-f', ended_at: Date.now() / 1000, end: 'done', usage: { requests: 1, tokens: 9 } })
  write({ type: 'report', id: 'c-f:3', turn: 'c-f/1', commission: 'c-f', status: 'done', text: '写好了', artifacts: made })
  const tail = page.locator('.turn[data-turn="c-f/1"]').getByTestId('turn-made')
  const panel = page.locator('.over__panel.is-file')
  const name = panel.getByRole('heading', { level: 2 })
  const sees = async (at: number) => {
    await tail.getByRole('button').nth(at).click()
    await expect(panel).toHaveCount(1)
    await expect(name).toHaveText(made[at]!.name)
    await expect(page.getByTestId('overview-back')).toBeFocused()
  }

  await sees(0)
  // The viewer of the browser draws it: it is given nothing to read by itself.
  await expect(panel.locator('iframe')).toHaveAttribute('src', /\/commissions\/c-f\/artifacts\/f0\/content#toolbar=0&navpanes=0&view=FitH$/)
  const [frame, all] = [await panel.locator('iframe').boundingBox(), await panel.boundingBox()]
  expect(frame!.height).toBeGreaterThan(all!.height - 80)

  await sees(1)
  // A long name gives way to what can be done; what is long scrolls under it, and nothing else does.
  const folder = panel.getByTestId('file-folder')
  await expect(folder).toBeInViewport({ ratio: 1 })
  expect(await name.evaluate((title) => title.scrollWidth > title.clientWidth)).toBe(true)
  const text = panel.locator('.fview__text')
  await text.evaluate((box) => { box.scrollTop = box.scrollHeight })
  await expect(panel.getByText('第 60 箱')).toBeInViewport()
  await expect(name).toBeInViewport()
  await folder.click()
  await expect.poll(() => mock.state.folders).toEqual(['f1'])

  await sees(2)
  // A wide table goes on to the side within its place.
  expect(await text.evaluate((box) => [box.scrollWidth > box.clientWidth, document.documentElement.scrollWidth <= innerWidth])).toEqual([true, true])
  await sees(3)
  await expect(panel.getByTestId('file-closed')).toBeVisible()
  await panel.getByTestId('file-folder-here').click()
  await expect.poll(() => mock.state.folders).toEqual(['f1', 'f3'])
  await page.keyboard.press('Escape')
  await expect(panel).toHaveCount(0)
  await expect(page.getByTestId('overview')).not.toHaveAttribute('data-panel')
})

test('it has the shell bring it to the front when another window asks for it, and nobody else', async ({ page }) => {
  await page.addInitScript(() => {
    const back: number[] = []
    Object.assign(window, { back, nekoWindowControl: { restore: () => { back.push(1) } } })
  })
  await open(page)
  const told = (data: unknown, from?: string) => page.evaluate(async ([data, from]) => {
    window.dispatchEvent(new MessageEvent('message', { data, origin: (from as string | undefined) ?? window.location.origin }))
    await new Promise(requestAnimationFrame)
    return (window as unknown as { back: number[] }).back.length
  }, [data, from])
  expect(await told({ type: 'neko:restore-window' }, 'http://elsewhere.test')).toBe(0)
  expect(await told({ type: 'something-else' })).toBe(0)
  expect(await told(null)).toBe(0)
  expect(await told({ type: 'neko:restore-window' })).toBe(1)
})

test('the console it opens is told to come to the front, also when it was there already', async ({ page }) => {
  await page.addInitScript(() => {
    const told: unknown[] = []
    // (Wide enough for all of it: as large as the main page opens it.)
    Object.defineProperty(window, 'screen', { value: { width: 1920, height: 1080, availWidth: 1920, availHeight: 1040, availLeft: 1920, availTop: 40 } })
    Object.assign(window, { told, open: (_url: string, name: string, size: string) => ({ focus: () => {}, postMessage: (data: unknown) => { told.push([name, size, data]) } }) })
  })
  await open(page)
  await page.getByTestId('agency-console').click()
  expect(await page.evaluate(() => (window as unknown as { told: unknown[] }).told)).toEqual([
    ['neko_plugin_dashboard', 'popup,width=1280,height=864,left=2240,top=128', { type: 'neko:restore-window' }],
  ])
})

test('what went to another familiar leaves the conversation it was in, without loading it anew', async ({ page }) => {
  await open(page)
  begins('c-q/1', mock.state.cursor + 1)
  write({ type: 'brief', id: 'c-q:2', turn: 'c-q/1', from: 'user', human: true, text: '这件要转给别的使魔' })
  const said = scroller(page).getByText('这件要转给别的使魔')
  await expect(said).toBeVisible()
  const before = await page.locator('.turn').count()
  const left = mock.state.journals.get('s-xiaodi')!.filter((each) => each.commission !== 'c-q')
  mock.state.journals.set('s-xiaodi', left)
  mock.state.cursor += 1
  mock.push('removed', { session: 's-xiaodi' })
  await expect(said).toHaveCount(0)
  await expect(page.locator('.turn')).toHaveCount(before - 1)
})

test('words taken back while nothing is heard of them: what the host made of them is stopped, that run of it', async ({ page }) => {
  await open(page)
  let go = () => {}
  const held = new Promise<void>((done) => { go = done })
  await page.route('**/sessions/*/commissions', async (route) => {
    const reply = await route.fetch()
    await held
    await route.fulfill({ response: reply })
  })
  // What is pushed of it does not come through either.
  await page.route('**/console/stream*', (route) => route.abort())
  await page.reload()
  await expect(field(page)).toBeVisible()
  await page.route('**/journal*', (route) => route.abort())
  await field(page).fill('把厨房再称一遍')
  await field(page).press('Enter')
  const going = page.getByTestId('sent-going')
  await expect(going).toContainText('还没有回音')
  await going.getByRole('button', { name: '放回输入框' }).click()
  await expect(field(page)).toHaveValue('把厨房再称一遍')
  await expect(scroller(page).getByText('把厨房再称一遍')).toHaveCount(0)
  expect(stops()).toEqual([])
  const made = mock.state.sessions.find((each) => each.id === 's-xiaodi')!.commission
  go()
  await expect.poll(() => mock.state.calls.filter((call) => call.path.endsWith('/take-back'))).toEqual([{ method: 'POST', path: `/console/commissions/${made.id}/take-back`, body: { run: made.run, seen: expect.any(Number), own: expect.any(Array) } }])
  await expect(field(page)).toHaveValue('把厨房再称一遍')
})

test('a stop says which run it is of, and one refused with a word goes by how the host says it stands', async ({ page }) => {
  mock.set('working')
  await open(page)
  const run = mock.state.sessions.find((each) => each.id === 's-xiaodi')!.commission.run
  await page.getByTestId('composer-stop').click()
  await expect(page.getByTestId('composer-stop')).toHaveCount(0)
  expect(mock.state.calls.find((call) => call.path.endsWith('/stop'))!.body).toEqual({ run })
  // It came to its end by itself, with the answer: there was nothing left to stop.
  mock.set('asking')
  await open(page)
  await notStopped(page, { stopped: false, status: 'done' })
  await page.getByTestId('ask-more').click()
  await page.locator('[data-answer="stop"]').click()
  await expect(card(page)).toHaveCount(0)
  await expect(page.locator('.heed')).toHaveCount(0)
})

test('refused, it says why; and what is likely too long is said before it is sent', async ({ page }) => {
  await open(page)
  await page.route('**/sessions/*/commissions', (route) => route.fulfill({ status: 409, json: { detail: { code: 'too_long' } } }))
  await field(page).fill('把搬家的事理一理。'.repeat(700))
  const before = await page.locator('.session__shell').boundingBox()
  await expect(page.getByTestId('composer-long')).toBeVisible()
  // In a place that was empty: the input is as high as without it.
  await page.getByTestId('composer-long').evaluate((el) => { (el as HTMLElement).style.display = 'none' })
  expect(await page.locator('.session__shell').boundingBox()).toEqual(before)
  await field(page).press('Enter')
  await expect(page.locator('.stream__lost')).toContainText('太长了，分几次说')
})

test('the host is told whether the conversation is on the screen', async ({ page }) => {
  await open(page)
  const seen = () => [...mock.state.listeners].filter((each) => each.sessions.includes('s-xiaodi')).map((each) => each.visible)
  await expect.poll(seen).toEqual([true])
  const look = (hidden: boolean) => page.evaluate((now) => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => now })
    document.dispatchEvent(new Event('visibilitychange'))
  }, hidden)
  await look(true)
  await expect.poll(seen).toEqual([false])
  await look(false)
  await expect.poll(seen).toEqual([true])
})

test('narrow, the list is its heads alone and nothing scrolls sideways', async ({ page }) => {
  for (const [width, strip] of [[1440, false], [1200, false], [1000, true]] as const) {
    await page.setViewportSize({ width, height: 720 })
    await open(page)
    expect(await page.locator('.rail--strip').count()).toBe(strip ? 1 : 0)
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  }
})
