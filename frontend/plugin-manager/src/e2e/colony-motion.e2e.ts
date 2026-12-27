import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { join } from 'node:path'
import { mkdir } from 'node:fs/promises'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis } from './plugin-manager-test-helpers'
import { bodyPoint, colonyReady, quietColony } from './colony-review-helpers'
import { installSettingsFixture } from './settings-fixture'

const roles = ['boss', 'worker', 'scout', 'inspector', 'planner', 'general', 'messenger']
const names = ['猫老大', '猫小弟', '侦察猫', '监工猫', '军师猫', '打工猫', '信使猫']
const states = [
  ['idle', 'idle', '待机'],
  ['working', 'working', '干活中'],
  ['waiting_user', 'waiting', '等回话'],
  ['asleep', 'sleeping', '睡觉'],
  ['compacting', 'thinking', '整理思考'],
  ['landing', 'landing', '合回中'],
  ['resolving', 'resolving', '解决冲突'],
  ['held', 'held', '等待确认'],
  ['unlanded', 'unlanded', '没合回去'],
] as const
async function capture(page: Page, info: TestInfo, name: string) {
  const root = process.env.NEKO_FAMILIAR_REVIEW_DIR
  if (!root) return
  // Capture settled UI colors without freezing the familiar's repeating animations.
  await page.evaluate(async () => {
    const transitions = document.getAnimations().filter((animation) => {
      const target = (animation.effect as KeyframeEffect | null)?.target
      return (
        animation instanceof CSSTransition &&
        target instanceof Element &&
        !target.closest('.sprite, [data-cat]')
      )
    })
    await Promise.all(transitions.map((animation) => animation.finished.catch(() => {})))
  })
  await mkdir(root, { recursive: true })
  await page.screenshot({ path: join(root, `${name}.png`), fullPage: true })
  await info.attach(name, { path: join(root, `${name}.png`), contentType: 'image/png' })
}
async function fixture(page: Page) {
  await stubCorePluginManagerApis(page)
  await page.addInitScript(() => {
    localStorage.setItem('locale', 'zh-CN')
    localStorage.setItem('neko-dark-mode', 'false')
  })
  const data = {
    state: 'idle',
    size: 42,
    revision: 0,
    timeline: [] as Record<string, unknown>[],
    unborn: false,
    contexts: false,
    pendingShadow: false,
  }
  const card = (role: string, index: number, clone = false) => ({
    id: role + (clone ? '-shadow' : ''),
    name: names[index],
    title: names[index] + (clone ? '·分身' : ''),
    kind: clone ? 'fork' : 'single',
    lanlan_name: 'Lan',
    runtime: 'builtin',
    workdir: 'D:/review',
    preset: clone ? 'shadow' : role,
    avatar: clone ? 'shadow' : role,
    label: '',
    description: '',
    duty: '',
    duty_by: '',
    doing: '',
    state: data.state,
    leader: data.size === 54,
    parent: clone ? role : null,
    model: 'agent-model',
    commission:
      data.state === 'working' || data.state === 'waiting_user'
        ? {
            id: `c-${role}${clone ? '-shadow' : ''}`,
            title: '正式资源本地验收',
            status: data.state,
            started_at: 0,
            ...(data.state === 'waiting_user'
              ? { ask: { id: 'q-' + role, kind: 'confirmation', question: '是否继续本地验收？' } }
              : {}),
          }
        : null,
  })
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: String(data.revision++),
        projects: [false, true].map((clone) => ({
          name: clone ? '职业分身' : '七种职业',
          description: '',
          workdir: 'D:/review',
          archived: false,
          done_today: 0,
          members: roles.map((r, i) => ({
            ...card(r, i, clone),
            ...(data.contexts
              ? {
                  state: states[i]![0],
                  leader: !clone && i === 0,
                  commission: null,
                  team: i < 3 ? `team-${clone}` : null,
                }
              : {}),
          })),
        })),
        loose: data.contexts
          ? [{ ...card('general', 5), id: 'loose-general', state: 'working', commission: null }]
          : [],
        channels: data.contexts
          ? [
              {
                card: {
                  ...card('messenger', 6),
                  id: 'channel-messenger',
                  state: 'idle',
                  commission: null,
                },
              },
            ]
          : [],
      },
    })
  )
  await page.route('**/console/waits*', (route) =>
    route.fulfill({ json: { success: true, waits: [], more: false } })
  )
  await page.route('**/console/commissions?*', (route) =>
    route.fulfill({
      json: {
        success: true,
        more: false,
        commissions: data.unborn
          ? roles.map((r, i) => ({
              id: 'future-' + r,
              title: '待入职',
              status: 'waiting_user',
              project: '七种职业',
              session_id: null,
              ask: {
                id: 'q-future-' + r,
                kind: 'permission',
                category: 'open_beside',
                options: ['once', 'deny'],
                detail: {
                  tool: 'beside',
                  title: '待入职',
                  preset: data.pendingShadow ? 'shadow' : r,
                  tree: true,
                  member: names[i],
                  project: '七种职业',
                  beside: r,
                  beside_session: r,
                },
              },
            }))
          : [],
      },
    })
  )
  await page.route('**/console/timeline?*', (route) => {
    const after = new URL(route.request().url()).searchParams.get('after')
    const index = data.timeline.findIndex((e) => e.cursor === after)
    const entries = index >= 0 ? data.timeline.slice(index + 1) : data.timeline
    const latest = String(data.timeline.at(-1)?.cursor ?? 'e0.m0')
    return route.fulfill({ json: { success: true, entries, next: latest, more: false, latest } })
  })
  return data
}

test('all professions and shadows retain registered costumes and readable poses on the canvas, led or not', async ({
  page,
}, info) => {
  test.setTimeout(90000)
  const data = await fixture(page)
  await page.setViewportSize({ width: 1660, height: 1140 })
  for (const size of [42, 54])
    for (const [state, pose] of states) {
      data.state = state
      data.size = size
      await page.goto(`${PREVIEW_ORIGIN}/ui/`)
      await colonyReady(page)
      const figures = page.locator('[data-testid="colony-field"] .sprite')
      await expect(figures).toHaveCount(14)
      await expect(page.locator(`.sprite[data-state="${pose}"]`)).toHaveCount(14)
      if (state === 'working') {
        // A computed animation-name alone can reference nonexistent scoped keyframes.
        expect(await figures.locator('.body-motion').evaluateAll(elements => elements.every(element => {
          const animation = element.getAnimations().find(item => item instanceof CSSAnimation)
          if (!(animation instanceof CSSAnimation) || animation.playState !== 'running') return false
          const sprite = element.closest('.sprite')!
          const role = sprite.classList.contains('is-clone') ? 'clone' : sprite.getAttribute('data-role')
          return animation.animationName.startsWith(`work-${role}-`) &&
            (animation.effect as KeyframeEffect).getKeyframes().length > 1
        }))).toBe(true)
      }
      await expect
        .poll(() =>
          figures
            .locator('img')
            .evaluateAll((images) =>
              images.every(
                (el) =>
                  (el as HTMLImageElement).complete && (el as HTMLImageElement).naturalWidth === 256
              )
            )
        )
        .toBe(true)
      for (const role of roles)
        for (const clone of [false, true]) {
          const f = page.locator(`[data-cat="${role}${clone ? '-shadow' : ''}"] .sprite`)
          await expect(f).toHaveAttribute('data-role', role)
          // Every one is laid out at 160 pixels; the canvas scales it (a leader a little larger).
          expect(await f.evaluate((el) => [el.clientWidth, el.clientHeight])).toEqual([160, 160])
        }
      await expect(page.locator('[data-cat="planner"] [data-part="glasses"]')).toHaveCSS(
        'opacity',
        '1'
      )
      await expect(page.locator('[data-cat="planner-shadow"] [data-part="planner-kit"]')).toHaveCSS(
        'opacity',
        '1'
      )
      await capture(page, info, `${size}-${pose}`)
      if (size === 42 && state === 'waiting_user') {
        // One question is open beside its familiar; the others wait with a mark.
        await expect(page.locator('[data-ask-bubble]')).toHaveCount(1)
        await expect(page.locator('[data-ask-bubble]')).toBeVisible()
        await expect(page.locator('[data-ask-label]')).toHaveCount(13)
        await capture(page, info, 'question-expanded')
      }
    }
})

test('everyone asleep breathes gently without a bubble, and stands still with reduced motion', async ({ page }) => {
  const data = await fixture(page)
  data.state = 'asleep'
  await page.setViewportSize({ width: 1660, height: 1140 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await expect(page.locator('.sprite[data-state="sleeping"]')).toHaveCount(14)
  /** How far the head and each z go within one breath, in shares of the familiar's size: set to each moment, not watched. */
  const reach = () => page.locator('.cc-cat').evaluateAll((cats) => cats.map((cat) => {
    const all = cat.querySelector('.sprite')!.getAnimations({ subtree: true })
    for (const each of all) each.pause()
    const seen = ['[data-layer="base"]', '.z-1 > img', '.z-2 > img', '.z-3 > img'].map((one) => cat.querySelector(one)!)
    const spans = seen.map(() => [Infinity, -Infinity])
    for (let at = 0; at <= 5600; at += 100) {
      for (const each of all) each.currentTime = at
      seen.forEach((el, i) => { const { top } = el.getBoundingClientRect(); spans[i] = [Math.min(spans[i]![0]!, top), Math.max(spans[i]![1]!, top)] })
    }
    return spans.map(([from, to]) => (to! - from!) / cat.getBoundingClientRect().height)
  }))
  await expect(page.locator('.mark.sleeping')).toHaveCount(0)
  await expect(page.locator('.mark.sleep-z')).toHaveCount(14 * 3)
  for (const [body, ...letters] of await reach()) {
    expect(body!).toBeGreaterThan(0.01)
    expect(body!).toBeLessThan(0.025)
    for (const span of letters) expect(span).toBeGreaterThan(0.04)
  }
  await page.emulateMedia({ reducedMotion: 'reduce' })
  for (const each of await reach()) for (const span of each) expect(span).toBe(0)
})

test('real pointer drags restore every profession and shadow, including an updated state while held', async ({
  page,
}, info) => {
  test.setTimeout(90000)
  const data = await fixture(page)
  await page.setViewportSize({ width: 1660, height: 1140 })
  for (const size of [42, 54]) {
    data.size = size
    data.state = 'resolving'
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await colonyReady(page)
    await quietColony(page)
    await expect(page.locator('.sprite')).toHaveCount(14)
    for (const role of roles)
      for (const clone of [false, true]) {
        const id = role + (clone ? '-shadow' : '')
        const cat = page.locator(`[data-cat="${id}"]`),
          f = cat.locator('.sprite')
        // Scroll directly without waiting for Playwright's stability check, which would otherwise
        // stall ~5s per leader familiar while the previous drop's heavy regroup spring settles.
        await cat.evaluate((el) => el.scrollIntoView({ block: 'nearest', inline: 'nearest' }))
        const { x, y } = await bodyPoint(page, id)
        await page.mouse.move(x, y)
        await page.mouse.down()
        // Up and to the left, away from the gate in the lower right corner: each drop moves its group a little,
        // and the last leader comes to stand right above the gate. Let go in there, it asks, and nobody else can be dragged.
        await page.mouse.move(x - 16, y - 8, { steps: 4 })
        await expect(f).toHaveAttribute('data-state', 'dragging')
        await expect(f.locator('.paper')).toHaveCount(0)
        await expect(f).toHaveAttribute('data-role', role)
        if (role === 'worker' && !clone) await capture(page, info, `${size}-dragging`)
        await page.mouse.up()
        await expect(f).toHaveAttribute('data-state', 'resolving')
        await expect(f).not.toHaveClass(/is-released/)
        await expect(f.locator('.paper')).toHaveCount(2)
      }
  }
  const cat = page.locator('[data-cat="planner-shadow"]'),
    f = cat.locator('.sprite')
  await cat.evaluate((el) => el.scrollIntoView({ block: 'nearest', inline: 'nearest' }))
  const at = await bodyPoint(page, 'planner-shadow')
  await page.mouse.move(at.x, at.y)
  await page.mouse.down()
  await page.mouse.move(at.x + 20, at.y + 10, { steps: 3 })
  await expect(f).toHaveAttribute('data-state', 'dragging')
  data.state = 'asleep'
  await expect(cat).toHaveAttribute('data-look', 'asleep', { timeout: 10000 })
  await page.mouse.up()
  await expect(f).toHaveAttribute('data-state', 'sleeping')
  await expect(f).not.toHaveClass(/is-released/)
  await capture(page, info, 'drag-restored-latest-sleep')
})

for (const view of ['colony', 'list'])
  for (const size of [42, 54])
    test(`cold history stays quiet and new landed cues finish once in ${view} at ${size}px`, async ({
      page,
    }, info) => {
      const data = await fixture(page)
      data.state = 'working'
      data.size = size
      const event = (cursor: string, id: string) => ({
        cursor,
        at: Date.now() / 1000,
        kind: 'landed',
        lanlan_name: 'Lan',
        project: '七种职业',
        session_id: id,
        commission_id: 'c-' + id,
        peer: null,
        text: '',
        detail: {},
      })
      data.timeline = [event('e1.m0', 'worker')]
      await page.setViewportSize({ width: 1660, height: 1140 })
      await page.goto(`${PREVIEW_ORIGIN}/ui/`)
      if (view === 'list') {
        await expect(page.locator('.sprite')).toHaveCount(14)
        const initial = page.waitForResponse((r) => r.url().includes('/console/timeline?'))
        await page.locator('[data-view="list"]').click()
        await initial
      }
      await expect(page.locator('.sprite[data-state="working"]')).toHaveCount(14)
      expect(await page.locator('.pose-success').count()).toBe(0)
      data.timeline.push(
        ...roles.flatMap((r, i) => [
          event(`e${i * 2 + 2}.m0`, r),
          event(`e${i * 2 + 3}.m0`, r + '-shadow'),
        ])
      )
      await expect(page.locator('.pose-success')).toHaveCount(14, { timeout: 10000 })
      const spark = page.locator('.pose-success .spark').first()
      expect(await spark.evaluate(element => {
        const animation = element.getAnimations().find(item => item instanceof CSSAnimation)!
        animation.pause()
        animation.currentTime = 1925
        return getComputedStyle(element).opacity
      })).toBe('0')
      await capture(page, info, `${view === 'list' ? 'list-' : ''}${size}-success-happy-eyes`)
      await expect(page.locator('.sprite[data-state="working"]')).toHaveCount(14)
      await expect(page.locator('.pose-success')).toHaveCount(0)
      await page.waitForTimeout(2200)
      await expect(page.locator('.pose-success')).toHaveCount(0)
    })

test('unborn previews keep the source costume and remain separate from real drags', async ({
  page,
}, info) => {
  const data = await fixture(page)
  data.state = 'working'
  data.unborn = true
  await page.setViewportSize({ width: 1660, height: 1140 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  const ghosts = page.locator('[data-look="unborn"] .sprite')
  await expect(ghosts).toHaveCount(7)
  for (const role of roles)
    await expect(page.locator(`[data-cat="beside:future-${role}"] .sprite`)).toHaveAttribute(
      'data-role',
      role
    )
  await capture(page, info, 'unborn-costumes')
})

test('real project, loose, channel, team and replay surfaces work in both themes and a narrow viewport', async ({
  page,
}, info) => {
  const data = await fixture(page)
  data.contexts = true
  data.timeline = ['started', 'landing_conflict', 'not_landed', 'landed'].map((kind, i) => ({
    cursor: `e${i + 1}.m0`,
    at: i + 1,
    kind,
    lanlan_name: 'Lan',
    project: '七种职业',
    session_id: 'worker',
    commission_id: 'c-worker',
    peer: null,
    text: '',
    detail: {},
  }))
  await page.setViewportSize({ width: 1660, height: 1140 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  // Two projects, the loose ones and the messengers: four groups, each with its tag and pad.
  await expect(page.locator('[data-tag]')).toHaveCount(4)
  await expect(page.locator('path[data-pad]')).toHaveCount(4)
  await expect(page.locator('[data-group="loose"] .sprite')).toHaveCount(1)
  await expect(page.locator('[data-group="channels"] .sprite')).toHaveCount(1)
  // The team with its leader there opens its list from beside the project's name.
  await expect(page.locator('[data-tag="project:七种职业"] [data-team-list]')).toHaveCount(1)
  await expect(page.locator('[data-team-list]')).toHaveCount(1)
  await capture(page, info, 'contexts-day')
  for (const [group, name] of [
    ['loose', 'loose-member'],
    ['channels', 'dialogue-messenger'],
  ] as const) {
    await page.locator(`[data-tag="${group}"]`).scrollIntoViewIfNeeded()
    await capture(page, info, name)
  }
  await page.getByTestId('replay-slider').press('Home')
  await page.getByTestId('replay-slider').press('ArrowRight')
  const worker = page.locator('[data-cat="worker"] .sprite')
  await expect(worker).toHaveAttribute('data-state', 'resolving')
  await worker.scrollIntoViewIfNeeded()
  await capture(page, info, 'replay-conflict')
  await page.getByTestId('replay-slider').press('ArrowRight')
  await expect(worker).toHaveAttribute('data-state', 'unlanded')
  await page.getByTestId('replay-now').click()
  await expect(worker).toHaveAttribute('data-state', 'working')
  await page.getByRole('button', { name: '切换到星辉', exact: true }).click()
  await expect(page.locator('html')).toHaveClass(/dark/)
  await expect(page.locator('html')).toHaveCSS('filter', 'none')
  await expect(page.locator('.mark.sleep-z').first()).toHaveCSS('filter', 'brightness(1.55)')
  await page.locator('[data-tag="project:七种职业"]').scrollIntoViewIfNeeded()
  await capture(page, info, 'contexts-night')
  await page.setViewportSize({ width: 430, height: 920 })
  await capture(page, info, 'contexts-narrow-night')
  await page.getByRole('button', { name: '切换到晴窗', exact: true }).click()
  await expect(page.locator('html')).not.toHaveClass(/dark/)
  await capture(page, info, 'contexts-narrow-day')
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await expect(worker.locator('.body-motion')).toHaveCSS('animation-name', 'none')
})

test('idle familiars stroll in the real territory while a picked-up familiar stays under pointer control', async ({
  page,
}, info) => {
  const data = await fixture(page)
  data.state = 'idle'
  await page.setViewportSize({ width: 1660, height: 1140 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  const cats = page.locator('[data-testid="colony-field"] [data-cat]')
  await expect(cats).toHaveCount(14)
  // Where each stands and how it hops, as the frame loop writes them.
  const positions = () =>
    cats.evaluateAll((els) =>
      els.map((el) => (el as HTMLElement).style.transform + '|' + el.querySelector<HTMLElement>('[data-wander]')!.style.transform)
    )
  const before = await positions()
  await expect
    .poll(async () => JSON.stringify(await positions()) !== JSON.stringify(before), {
      timeout: 12000,
    })
    .toBe(true)
  await capture(page, info, 'idle-strolling')
  const worker = page.locator('[data-cat="worker"]')
  await worker.scrollIntoViewIfNeeded()
  const at = await bodyPoint(page, 'worker')
  await page.mouse.move(at.x, at.y)
  await page.mouse.down()
  await page.mouse.move(at.x + 12, at.y + 6, { steps: 3 })
  await expect(worker.locator('.sprite')).toHaveAttribute('data-state', 'dragging')
  // Held still, it stays under the pointer while the others go on strolling.
  const held = await worker.evaluate((el) => (el as HTMLElement).style.transform)
  await page.waitForTimeout(3000)
  expect(await worker.evaluate((el) => (el as HTMLElement).style.transform)).toBe(held)
  await page.mouse.up()
  await expect(worker.locator('.sprite')).toHaveAttribute('data-state', 'idle')
})

test('list cards use formal art for every role and shadow, keep delivery poses, and render in both themes', async ({
  page,
}, info) => {
  test.setTimeout(60000)
  const data = await fixture(page)
  await page.setViewportSize({ width: 1440, height: 1140 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await page.locator('[data-view="list"]').click()
  for (const [state, pose] of states) {
    data.state = state
    await page.reload()
    const figures = page.locator('[data-testid="familiar-board"] .sprite')
    await expect(figures).toHaveCount(14)
    await expect(
      page.locator(`[data-testid="familiar-board"] .sprite[data-state="${pose}"]`)
    ).toHaveCount(14)
    for (const role of roles)
      for (const clone of [false, true])
        await expect(
          page.locator(`[data-familiar="${role}${clone ? '-shadow' : ''}"] .sprite`)
        ).toHaveAttribute('data-role', role)
    if (['working', 'resolving', 'unlanded'].includes(state))
      await capture(page, info, `list-42-${pose}`)
  }
  data.state = 'working'
  data.size = 54
  await page.reload()
  await expect(page.locator('[data-testid="familiar-board"] .sprite')).toHaveCount(14)
  expect(
    await page
      .locator('[data-familiar="worker-shadow"] .sprite')
      .evaluate((el) => [el.clientWidth, el.clientHeight])
  ).toEqual([54, 54])
  await capture(page, info, 'list-54-working')
  await page.getByTestId('theme-switcher').click()
  await expect(page.locator('html')).toHaveClass(/dark/)
  await expect(page.locator('html')).toHaveCSS('filter', 'none')
  await capture(page, info, 'list-night')
  await page.setViewportSize({ width: 430, height: 920 })
  await capture(page, info, 'list-narrow-night')
})

test('pending list cards, space member cards and role settings share the formal artwork', async ({
  page,
}, info) => {
  await page.route('**/console/**', (route) =>
    route.fulfill({
      json: {
        success: true,
        entries: [],
        items: [],
        cards: [],
        familiars: [],
        trees: [],
        topics: [],
        projects: [],
        rules: [],
        text: '',
        more: false,
      },
    })
  )
  const data = await fixture(page)
  data.state = 'working'
  data.unborn = true
  await page.setViewportSize({ width: 1440, height: 1140 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await page.locator('[data-view="list"]').click()
  await expect(page.locator('[data-beside] .sprite[data-state="unborn"]')).toHaveCount(7)
  await expect(page.locator('[data-beside="future-worker"] [data-part="hardhat"]')).toHaveCount(2)
  await capture(page, info, 'list-unborn')
  data.unborn = false
  const projects = ['七种职业', '职业分身'].map((name) => ({
    name,
    description: '',
    status: 'active',
    workdir: 'D:/review',
    commissions: 0,
    entries: 0,
    notes: 0,
    reviews: 0,
  }))
  await page.route('**/console/space/projects', (route) => route.fulfill({ json: { projects } }))
  await page.goto(
    `${PREVIEW_ORIGIN}/ui/familiars/space?project=${encodeURIComponent('七种职业')}&tab=familiars`
  )
  await expect(page.locator('[data-testid="familiars-pane"] .sprite')).toHaveCount(7)
  for (const role of roles)
    await expect(page.locator(`[data-familiar="${role}"] .sprite`)).toHaveAttribute('data-role', role)
  await capture(page, info, 'space-members')
  await page.goto(
    `${PREVIEW_ORIGIN}/ui/familiars/space?project=${encodeURIComponent('职业分身')}&tab=familiars`
  )
  await expect(page.locator('[data-testid="familiars-pane"] .sprite')).toHaveCount(7)
  for (const role of roles)
    await expect(page.locator(`[data-familiar="${role}-shadow"] .sprite`)).toHaveAttribute('data-role', role)
  await capture(page, info, 'space-shadows')
  await page.route('**/console/runtime', (route) =>
    route.fulfill({
      json: {
        dsh: {
          version: '',
          supported: false,
          installed: false,
          downloading: false,
          last_error: null,
          last_error_code: null,
          preference: 'builtin',
          sessions: 0,
        },
        plugins: [],
      },
    })
  )
  // The role models are one of the cards of the settings now: the others beside it are answered too.
  await installSettingsFixture(page)
  await page.route('**/console/role-models*', (route) =>
    route.fulfill({
      json: {
        presets: [...roles, 'shadow'].map((preset) => ({
          preset,
          label: '',
          source: 'builtin',
          valid: true,
          setting: null,
          default: 'agent',
          can_inherit: false,
          in_effect: {
            follows: 'default',
            model: '本地验收模型',
            agent: true,
            free: false,
            fallback: null,
          },
        })),
        slots: [],
        slots_error: null,
      },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/familiars/runtime?tab=roles`)
  await expect(page.locator('[data-preset] .sprite')).toHaveCount(8)
  for (const role of roles)
    await expect(page.locator(`[data-preset="${role}"] .sprite`)).toHaveAttribute('data-role', role)
  await expect(page.locator('[data-preset="shadow"] .sprite')).toHaveAttribute('data-avatar', 'shadow')
  await capture(page, info, 'role-settings')
})

for (const view of ['colony', 'list', 'detail'] as const)
  test(`pending shadows inherit all seven original costumes in ${view}`, async ({ page }, info) => {
    test.setTimeout(60000)
    await page.route('**/console/**', (route) =>
      route.fulfill({
        json: {
          success: true,
          entries: [],
          items: [],
          cards: [],
          familiars: [],
          trees: [],
          topics: [],
          projects: [],
          rules: [],
          text: '',
          more: false,
        },
      })
    )
    const data = await fixture(page)
    data.state = 'working'
    data.unborn = true
    data.pendingShadow = true
    await page.setViewportSize({ width: 1440, height: 1140 })
    if (view === 'detail') {
      await page.route('**/console/space/projects', (route) =>
        route.fulfill({
          json: {
            projects: [
              {
                name: '七种职业',
                description: '',
                status: 'active',
                workdir: 'D:/review',
                commissions: 0,
                entries: 0,
                notes: 0,
                reviews: 0,
              },
            ],
          },
        })
      )
      for (const role of roles) {
        await page.goto(
          `${PREVIEW_ORIGIN}/ui/familiars/space?project=${encodeURIComponent('七种职业')}&tab=familiars&familiar=${role}`
        )
        await expect(page.locator(`[data-detail="${role}"]`)).toBeVisible()
        const ghost = page.locator(`[data-beside="future-${role}"] .sprite`)
        await expect(ghost).toHaveAttribute('data-avatar', 'shadow')
        await expect(ghost).toHaveAttribute('data-role', role)
        await expect(ghost).toHaveAttribute('data-state', 'unborn')
        if (role === 'planner' || role === 'worker') {
          await ghost.scrollIntoViewIfNeeded()
          await capture(page, info, `audit-detail-pending-${role}`)
        }
      }
      return
    }
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    if (view === 'list') await page.locator('[data-view="list"]').click()
    for (const role of roles) {
      const selector =
        view === 'colony'
          ? `[data-cat="beside:future-${role}"] .sprite`
          : `[data-beside="future-${role}"] .sprite`
      const ghost = page.locator(selector)
      await expect(ghost).toHaveAttribute('data-avatar', 'shadow')
      await expect(ghost).toHaveAttribute('data-role', role)
      await expect(ghost).toHaveAttribute('data-state', 'unborn')
    }
    await capture(page, info, `audit-${view}-pending-shadows`)
  })
