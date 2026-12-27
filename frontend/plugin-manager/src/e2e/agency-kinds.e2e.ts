/** A familiar of another program, from being picked to being given its first task, against the same stand-in for the host as `agency.e2e.ts`. */
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { createMock } from '../../scripts/agency-mock.mjs'

let mock: ReturnType<typeof createMock>
let origin: string
test.beforeEach(async ({ page }) => {
  mock = createMock({ scene: 'idle', pace: 60 })
  origin = `http://127.0.0.1:${await mock.listen(0)}`
  await page.addInitScript(() => { localStorage.setItem('locale', 'zh-CN'); localStorage.setItem('neko-dark-mode', 'false') })
})
test.afterEach(async () => { await mock.close() })
const asked = (method: string, path: RegExp) => mock.state.calls.filter((call) => call.method === method && path.test(call.path)).map((call) => call.body)

test('one of another program is summoned with an account, given somebody to call in, and put to work', async ({ page }) => {
  await page.goto(`${origin}/ui/agency`)
  await expect(page.locator('.home')).toBeVisible()
  await page.keyboard.press('Control+n')
  await page.locator('.tile[data-kind="codex"]').click()
  // The one with room left that nobody works with; the one that is used up cannot be picked.
  await expect(page.locator('[data-account="acc_work"]')).toHaveAttribute('aria-checked', 'true')
  await expect(page.locator('[data-account="acc_spare"]')).toBeDisabled()
  await page.getByTestId('summon-take').click()
  await page.getByTestId('summon-about').fill('把搬家清单按重量排好')
  await page.locator('input[data-testid="summon-name"], [data-testid="summon-name"] input').fill('搬家')
  await page.getByTestId('summon-make').click()

  await expect(page).toHaveURL(/\/agency\/s\/s-new-/)
  expect(asked('POST', /familiars$/)).toEqual([expect.objectContaining({ name: '搬家', runtime: 'codex', account: 'acc_work', duty: '把搬家清单按重量排好' })])

  await page.getByTestId('session-more').click()
  await page.getByRole('menuitem', { name: '可以请谁帮忙' }).click()
  await page.locator('.mates li[data-kind="claude-code"] .el-checkbox').click()
  await expect.poll(() => asked('PATCH', /partners$/)).toEqual([{ changes: [{ runtime: 'claude-code', does: 'add', note: '' }] }])
  await page.keyboard.press('Escape')

  await page.getByTestId('composer-field').fill('先排客厅的')
  await page.keyboard.press('Enter')
  await expect.poll(() => asked('POST', /commissions$/)).toEqual([{ text: '先排客厅的', request: expect.any(String) }])
})

test('asked by the console to summon one of a kind, it begins with that kind, whatever was chosen there since', async ({ page }) => {
  const go = (to: string) => page.evaluate((to) => (window as unknown as { nekoAgencyGo: (page: string) => void }).nekoAgencyGo(to), to)
  const one = page.locator('.summon__one h2')
  const name = page.locator('input[data-testid="summon-name"], [data-testid="summon-name"] input')
  await page.goto(`${origin}/ui/agency/summon?kind=codex&step=what`)
  await expect(one).toHaveText('Codex')
  await page.getByTestId('summon-back').click()
  await page.locator('.tile[data-kind="claude-code"]').click()
  await page.getByTestId('summon-take').click()
  await expect(one).toHaveText('Claude Code')
  await name.fill('搬家')
  // The address is what it was all along.
  await expect(page).toHaveURL(/summon\?kind=codex&step=what$/)
  await go('/summon?kind=codex&step=what')
  await expect(one).toHaveText('Codex')
  await expect(name).toHaveValue('')
  // Asked for no kind, it goes where one is picked; asked again, what is filled in there stays.
  await go('/summon')
  await expect(page).toHaveURL(/\/agency\/summon$/)
  await page.locator('.tile[data-kind="codex"]').click()
  await page.getByTestId('summon-take').click()
  await name.fill('搬家')
  await go('/summon')
  await page.evaluate(() => new Promise((done) => setTimeout(done, 400)))
  await expect(name).toHaveValue('搬家')
})

test('a second account is signed in to in its own window, and is there to pick once that is done', async ({ page }) => {
  await page.goto(`${origin}/ui/agency/summon?kind=codex`)
  await page.getByTestId('summon-more-about').click()
  await expect(page).toHaveURL(/\/agency\/kinds\/codex/)
  await page.getByTestId('account-add').click()
  await expect(page.getByTestId('account-second')).toContainText('额度用完了，不会自动换到下一个')
  await page.locator('.desk__field[data-field="name"] input').fill('家里的')
  await page.getByTestId('account-go').click()
  await expect(page.locator('.el-dialog')).toBeHidden()
  const mine = page.locator('.alist__row').filter({ hasText: '家里的' })
  await expect(mine).toContainText('在等你登录')
  expect(asked('POST', /accounts$/)).toEqual([{ login: 'subscription', name: '家里的', understood: true }])
  // Done over there; nobody presses anything here.
  mock.state.kinds!.signedIn(await mine.getAttribute('data-account'))
  await expect(mine).toHaveAttribute('data-state', 'ok')

  await mine.locator('.action-menu__trigger').click()
  await page.locator('[data-action="rename"]').click()
  // The menu it was opened from does not keep the keys.
  await expect(page.locator('.desk__field[data-field="name"] input')).toBeFocused()
  await page.keyboard.press('Control+a')
  await page.keyboard.type('自己的')
  await page.keyboard.press('Enter')
  await expect(page.locator('.alist__row').filter({ hasText: '自己的' })).toHaveCount(1)

  await page.locator('.alist__row').filter({ hasText: '自己的' }).locator('.action-menu__trigger').click()
  mock.state.kinds!.kept = ['C:\\Users\\me\\AppData\\Local\\N.E.K.O\\state\\familiar_accounts\\before-sharing\\acc_0a1b2c3d\\projects.before-sharing']
  await page.locator('[data-action="remove"]').click()
  await expect(page.locator('.el-dialog')).toContainText('不会替你在那一家退出登录')
  // An Enter leaves it as it is.
  await expect(page.locator('.el-dialog__footer button').first()).toBeFocused()
  await page.getByTestId('account-go').click()
  await expect(page.locator('.alist__row')).toHaveCount(3)
  // What was put aside of its sessions is not gone with it, and where it is stays until it was read.
  await expect(page.locator('.desk__command')).toContainText('before-sharing')
  await page.getByTestId('account-go').click()
  await expect(page.locator('.el-dialog')).toBeHidden()
})

/** One that cannot go on: its account is used up. */
function useUp() {
  mock.set('stuck')
  const row = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  const account = { id: 'acc_spare', name: '备用' }
  Object.assign(row, { runtime: 'codex', account })
  row.commission.stuck_on_runtime = { wanted: 'codex', code: 'account_quota', reason: 'usage limit reached', account, resets_at: Date.now() / 1000 + 2 * 3600 }
}

test('what one could not go on with for its account is given to another, with an account that is not used up', async ({ page }) => {
  useUp()
  await page.goto(`${origin}/ui/agency/s/s-xiaodi`)
  // Of a kind with several it is said which it works with.
  await expect(page.getByTestId('session-head')).toContainText('备用')
  await expect(page.locator('.line[data-session="s-xiaodi"]')).toContainText('账号额度用完了')
  const trouble = page.getByTestId('turn-trouble').last()
  await expect(trouble).toContainText('用的是「备用」 · 2 小时后回来')
  // Not before there is anything left: said where it stands, and nothing is begun.
  await trouble.getByTestId('trouble-act').click()
  await expect(trouble.getByTestId('trouble-wait')).toContainText('2 小时后额度才回来')
  expect(asked('POST', /commissions$/)).toEqual([])
  await trouble.getByTestId('trouble-another').click()
  await expect(page.getByTestId('summon')).toContainText('让谁来')
  await expect(page.locator('[data-account="acc_spare"]')).toBeDisabled()
  await page.getByTestId('summon-take').click()
  const words = await page.getByTestId('summon-about').inputValue()
  expect(words).not.toBe('')
  await page.locator('input[data-testid="summon-name"], [data-testid="summon-name"] input').fill('接手的')
  await page.getByTestId('summon-make').click()
  await expect(page).toHaveURL(/\/agency\/s\/s-new-/)
  expect(asked('POST', /familiars$/)).toEqual([expect.objectContaining({ name: '接手的', account: 'acc_work', duty: '' })])
  expect(asked('POST', /commissions$/)).toEqual([{ text: words, request: expect.any(String) }])
})

for (const [when, last] of [['somebody is made for it', '**/console/familiars'], ['that one is given it', '**/console/sessions/*/commissions']] as const) {
  test(`the window is loaded anew just as ${when}: it is given to the one that was made, once`, async ({ page }) => {
    useUp()
    await page.goto(`${origin}/ui/agency/s/s-xiaodi`)
    await page.getByTestId('trouble-another').last().click()
    // Loaded anew while the form is open, it is summoned for that all the same.
    await expect(page.getByTestId('summon-take')).toBeEnabled()
    await page.reload()
    await page.getByTestId('summon-take').click()
    const words = await page.getByTestId('summon-about').inputValue()
    expect(words).not.toBe('')
    await page.locator('input[data-testid="summon-name"], [data-testid="summon-name"] input').fill('接手的')
    // The host has it, and the page is gone before it hears of that.
    const done = new Promise<void>((heard) => { void page.route(last, async (route) => { await route.fetch(); heard() }, { times: 1 }) })
    await page.getByTestId('summon-make').click()
    await done
    await page.reload()

    await expect(page).toHaveURL(/\/agency\/s\/s-new-/)
    await expect(page.getByTestId('session-head')).toContainText('接手的')
    expect(asked('POST', /familiars$/)).toHaveLength(1)
    const made = mock.state.sessions.filter((each) => each.name === '接手的')
    expect(made).toHaveLength(1)
    const given = asked('POST', /commissions$/)
    expect(new Set(given.map((each) => each.request)).size).toBe(1)
    const briefs = mock.state.journals.get(made[0]!.id)!.filter((each) => each.type === 'brief')
    expect(briefs.map((each) => each.text)).toEqual([words])
  })
}

/** An answer that was carried along, in the line it is shown in with what was asked; and by how much each stands out of its place. */
async function answered(page: Page, asked: string, text: string, more = {}) {
  useUp()
  const journal = mock.state.journals.get('s-xiaodi')!
  const turn = journal.filter((each) => each.type === 'turn').pop()!
  const at = Math.max(...journal.map((each) => each.cursor)) + 1
  journal.push({ type: 'brief', id: `${turn.commission}:${at}`, cursor: at, rev: at, at: turn.at, turn: turn.id, commission: turn.commission, from: 'user', human: true, earlier: true, asked, text, ...more })
  await page.goto(`${origin}/ui/agency/s/s-xiaodi`)
  const line = page.locator('.turn__asked .step__line')
  await expect(line).toContainText(asked)
  const cut = await line.evaluate((each) => {
    const by = (one: Element) => one.scrollWidth - one.clientWidth
    return { question: by(each.querySelector('.step__what')!), answer: by(each.querySelector('.step__end > span')!), line: by(each) }
  })
  return { line, cut }
}
test('however long an answer was, what was asked stands beside it, and all of it is there once the line is opened', async ({ page }) => {
  // (With something in it that has no place to break.)
  const words = `${'按体积排，电视单独一趟；'.repeat(12)}https://example.com/${'a'.repeat(160)}`
  const { line, cut } = await answered(page, '一样重的时候按什么排？', words)
  expect(cut).toEqual({ question: 0, answer: expect.any(Number), line: 0 })
  expect(cut.answer).toBeGreaterThan(0)
  await line.click()
  const all = page.locator('.turn__asked .note')
  await expect(all).toHaveText(words)
  expect(await all.evaluate((each) => each.scrollWidth - each.clientWidth)).toBe(0)
})
test('however long what was asked is, a short answer stands beside it whole', async ({ page }) => {
  const { cut } = await answered(page, '跑这条命令之前要不要先备份一份总表？'.repeat(12), '可以，先备份', { unsaid: true })
  expect(cut).toEqual({ question: expect.any(Number), answer: 0, line: 0 })
  expect(cut.question).toBeGreaterThan(0)
})

test('an agent of another maker is not called in by an Enter: the keys stand on the button that refuses', async ({ page }) => {
  mock.set('asking')
  const row = mock.state.sessions.find((each) => each.id === 's-xiaodi')!
  row.ask = { ...row.ask, category: 'open_session', options: ['always', 'session', 'once', 'deny'], detail: { runtime: 'claude-code', partner: 'Claude Code', by: row.name, title: '补登录页的用例', tool: 'hand_to_partner', preset: 'worker' } }
  await page.goto(`${origin}/ui/agency/s/s-xiaodi`)
  const card = page.getByTestId('ask-card')
  await expect(card).toContainText('花的是你 Claude Code 账号上的额度')
  await expect(page.getByTestId('ask-refuse')).toBeFocused()
  await expect(card.locator('.ask__keys')).not.toContainText('Enter')
  await page.getByTestId('ask-main').click()
  await expect.poll(() => asked('POST', /answer$/).map((body) => body.choice)).toEqual(['once'])
})

test('a conversation is seen however it is come to: from the list, and right after somebody was summoned', async ({ page }) => {
  // Playwright takes what is wholly transparent for visible, so that is asked about by itself.
  const talk = page.locator('.stream__inner')
  await page.goto(`${origin}/ui/agency`)
  await page.locator('.line[data-session="s-xiaodi"]').click()
  await expect(talk).toHaveCSS('opacity', '1')
  await page.locator('.line[data-session="s-zhencha"]').click()
  await expect(page).toHaveURL(/s-zhencha/)
  await expect(talk).toHaveCSS('opacity', '1')
  await page.goto(`${origin}/ui/agency/summon?kind=codex`)
  await page.getByTestId('summon-take').click()
  await page.locator('input[data-testid="summon-name"], [data-testid="summon-name"] input').fill('搬家')
  await page.getByTestId('summon-make').click()
  await expect(page).toHaveURL(/\/agency\/s\/s-new-/)
  await expect(talk).toHaveCSS('opacity', '1')
})

test('whom one may call in is asked of the familiar it was opened for, and of no other after it', async ({ page }) => {
  await page.goto(`${origin}/ui/agency`)
  await page.locator('.line[data-session="s-zhencha"]').click()
  await page.getByTestId('session-more').click()
  await page.getByRole('menuitem', { name: '可以请谁帮忙' }).click()
  await expect(page.locator('.mates').first()).toBeVisible()
  await page.goBack()
  await expect(page.locator('.mates')).toHaveCount(0)
  await page.locator('.line[data-session="s-xiaodi"]').click()
  await expect(page.locator('.stream__inner')).toHaveCSS('opacity', '1')
  await expect(page.locator('.mates')).toHaveCount(0)
})

test('the program of another maker is fetched at a press, given up, fetched after all, and removed again', async ({ page }) => {
  const kinds = mock.state.kinds!
  await page.goto(`${origin}/ui/agency/kinds/opencode`)
  await page.getByTestId('bring-fetch').click()
  await expect(page.getByTestId('bring-cancel')).toBeVisible()
  kinds.installation.opencode.install.doing.done_bytes = 54 * 1024 * 1024
  await expect(page.locator('[data-step="fetch"]')).toContainText('下了 54.0 MB，共 125 MB')
  // It goes on over there: whoever comes back finds it as far as it is.
  await page.reload()
  await expect(page.locator('[data-step="fetch"]')).toContainText('下了 54.0 MB')
  await page.getByTestId('bring-cancel').click()
  await expect(page.getByTestId('bring-fetch')).toBeVisible()
  expect(asked('POST', /opencode\/install\/cancel$/)).toHaveLength(1)

  await page.getByTestId('bring-fetch').click()
  await expect(page.getByTestId('bring-cancel')).toBeVisible()
  kinds.failed('opencode', { code: 'runtime_install_disk', short: 300 * 1024 * 1024 })
  await expect(page.locator('[data-step="fetch"]')).toContainText('还差 300 MB')
  await page.getByTestId('bring-fetch').click()
  await expect(page.getByTestId('bring-cancel')).toBeVisible()
  kinds.arrived('opencode')
  await expect(page.locator('[data-fact="by"]')).toContainText('我们装的')
  await expect(page.locator('[data-step="fetch"]')).toHaveCount(0)

  await page.getByTestId('kind-uninstall').click()
  await page.getByTestId('kind-uninstall-confirm').click()
  await expect(page.getByTestId('bring-fetch')).toBeVisible()
  expect(asked('POST', /opencode\/uninstall$/)).toHaveLength(1)
})

test('a key that no longer holds is changed, and the kind can come again', async ({ page }) => {
  await page.goto(`${origin}/ui/agency/kinds/codebuddy`)
  await expect(page.getByTestId('bring-signin')).toBeVisible()
  await page.locator('.alist__row[data-account="acc_key"] .action-menu__trigger').click()
  await page.locator('[data-action="key"]').click()
  await page.locator('.desk__field[data-field="key"] input').fill('sk-example')
  await page.getByTestId('account-go').click()
  await expect(page.locator('.alist__row[data-account="acc_key"]')).toHaveAttribute('data-state', 'unknown')
  await expect(page.getByTestId('bring-signin')).toHaveCount(0)
})

test('in the list those asleep and at work move a little and nobody else; the large one moves in layers; with reduced motion none does', async ({ page }) => {
  const rows = mock.state.sessions.filter((row) => !row.archived)
  Object.assign(rows[0]!, { state: 'asleep', ask: null, unread: false, last_failed: false, subagents_running: 0 })
  Object.assign(rows[1]!, { state: 'working', ask: null, unread: false, last_failed: false })
  Object.assign(rows[2]!, { state: 'idle', ask: null, unread: false, last_failed: false, unlanded: false, subagents_running: 0 })
  await page.goto(`${origin}/ui/agency`)
  /** Whose head moves, by how it stands. */
  const moving = () => page.locator('.rail [data-session] .nk-fam').evaluateAll((heads) => heads.map((head) => [head.className.match(/is-(\w+)/)?.[1], head.querySelector('img')!.getAnimations().length]))
  await expect(page.locator('.rail .nk-fam.is-sleeping').first()).toBeVisible()
  const heads = await moving()
  for (const [pose, count] of heads) expect([pose, count]).toEqual([pose, pose === 'sleeping' || pose === 'working' ? 1 : 0])
  expect(new Set(heads.map(([pose]) => pose))).toEqual(new Set([...heads.map(([pose]) => pose), 'sleeping', 'working', 'idle']))

  await page.goto(`${origin}/ui/agency/summon`)
  // The heads to choose from stand still.
  expect(await page.locator('.tile .nk-fam img').evaluateAll((all) => all.reduce((sum, one) => sum + one.getAnimations().length, 0))).toBe(0)
  await page.locator('.tile:has(.khead--away)').first().click()
  const large = page.locator('.figure__rig .sprite[data-state="sleeping"]')
  await expect(large).toBeVisible()
  const running = () => large.evaluate((el) => el.getAnimations({ subtree: true }).filter((each) => each.playState === 'running').length)
  // Its body and three Zs.
  expect(await running()).toBe(4)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await expect.poll(running).toBe(0)
  await page.goto(`${origin}/ui/agency`)
  await expect(page.locator('.rail .nk-fam.is-sleeping').first()).toBeVisible()
  for (const [, count] of await moving()) expect(count).toBe(0)
})
