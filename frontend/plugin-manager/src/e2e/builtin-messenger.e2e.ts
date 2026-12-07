import { test, expect, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, isolateAppearanceApis, adapter } from './plugin-manager-test-helpers'

const qqCatalog = (state = 'stopped', status_error = false) => ({
  id: 'qq-official', platform: 'qq_official', name: 'QQ 官方平台',
  description: 'QQ', mark: 'QQ', capabilities: ['direct', 'group', 'text'],
  state, configured: true, status_error,
})

async function fixture(page: Page) {
  await isolateAppearanceApis(page)
  await page.addInitScript(() => localStorage.setItem('locale', 'zh-CN'))
  let status = {
    id: 'qq-official',
    platform: 'qq_official',
    plugin_id: '@host:qq_official',
    state: 'stopped',
    error: '',
    last_inbound: '',
    received: 0,
    sent: 0,
    secret_configured: true,
    config: { app_id: '123456', sandbox: true, revision: 1, auto_connect: false },
  }
  await page.route('**/console/platform-adapters', (route) =>
    route.fulfill({ json: { adapters: [qqCatalog(status.state)] } }))
  const configWrites: Record<string, unknown>[] = []
  const preferenceWrites: Record<string, unknown>[] = []
  const connectionCalls: string[] = []
  await page.route('**/console/adapters/qq-official', (route) => route.fulfill({ json: status }))
  await page.route('**/console/adapters/qq-official/config', async (route) => {
    const body = route.request().postDataJSON()
    configWrites.push(body)
    status = {
      ...status,
      config: { ...status.config, app_id: body.app_id, sandbox: body.sandbox, revision: body.revision + 1 },
    }
    await route.fulfill({ json: status })
  })
  await page.route('**/console/adapters/qq-official/auto-connect', async (route) => {
    const body = route.request().postDataJSON()
    preferenceWrites.push(body)
    status = {
      ...status,
      config: { ...status.config, auto_connect: body.auto_connect, revision: body.revision + 1 },
    }
    await route.fulfill({ json: status })
  })
  await page.route('**/console/adapters/qq-official/start', async (route) => {
    connectionCalls.push('start')
    status = { ...status, state: 'connected' }
    await route.fulfill({ json: status })
  })
  await page.route('**/console/adapters/qq-official/stop', async (route) => {
    connectionCalls.push('stop')
    status = { ...status, state: 'stopped' }
    await route.fulfill({ json: status })
  })
  return { configWrites, preferenceWrites, connectionCalls }
}

test('内置 QQ 可配置启停、密钥不回填、无额外会话授权', async ({ page }, info) => {
  const { configWrites } = await fixture(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters/qq-official`)
  await expect(
    page.getByRole('heading', { name: 'QQ 官方平台', exact: true, level: 1 })
  ).toBeVisible()
  await page.getByText('手动配置', { exact: true }).click()
  const secret = page.getByPlaceholder('已保存，留空保持不变')
  await expect(secret).toHaveValue('')
  await page.getByRole('button', { name: '保存配置', exact: true }).click()
  await expect.poll(() => configWrites.length).toBe(1)
  expect(configWrites[0]).not.toHaveProperty('client_secret')
  await page.getByRole('button', { name: '启动连接', exact: true }).click()
  await expect(page.locator('.page-heading .el-tag')).toHaveText('已连接')
  await expect(page.getByRole('button', { name: '保存配置', exact: true })).toBeDisabled()
  await page.getByRole('button', { name: '停止', exact: true }).click()
  await expect(page.locator('.page-heading .el-tag')).toHaveText('未连接')
  await expect(page.getByText('QQ 会话授权', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('tab', { name: '会话与授权' })).toHaveCount(0)
  await page.screenshot({
    path: info.outputPath('qq-official.png'),
    fullPage: true,
    animations: 'disabled',
  })
  await expect(
    page.locator('.sidebar').getByRole('button', { name: '提示词管理', exact: true })
  ).toHaveCount(0)
  await expect(page.getByRole('link', { name: '管理回复提示词' })).toHaveCount(0)
})

test('QQ 窄窗口无水平溢出，过期配置保留草稿', async ({ page }) => {
  await fixture(page)
  await page.setViewportSize({ width: 760, height: 850 })
  await page.route('**/console/adapters/qq-official/config', (route) =>
    route.fulfill({
      status: 409,
      json: { detail: { code: 'settings_changed_reload' } },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters/qq-official`)
  await page.getByText('手动配置', { exact: true }).click()
  const appId = page.getByRole('textbox', { name: 'AppID', exact: true })
  await appId.fill('987654')
  await page.getByRole('button', { name: '保存配置', exact: true }).click()
  await expect(
    page.getByText('配置已在其他页面修改，请重新加载后再保存。', { exact: true })
  ).toBeVisible()
  await expect(appId).toHaveValue('987654')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('平台总览与 MCP 平级、适配器搜索与子页返回', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 1080 })
  await fixture(page)
  await page.route('**/plugins?*', (route) =>
    route.fulfill({
      json: {
        plugins: [
          adapter,
          { ...adapter, id: 'mcp_adapter', name: 'MCP 适配器' },
          { ...adapter, id: 'not-an-adapter', name: '普通插件', type: 'plugin' },
        ],
        message: '',
      },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters`)
  await expect(page.getByRole('heading', { name: '平台适配器', exact: true })).toBeVisible()
  const sidebar = page.locator('.sidebar')
  await expect(sidebar.getByRole('button', { name: '平台适配器', exact: true })).toHaveAttribute(
    'aria-current',
    'page'
  )
  await expect(sidebar.getByRole('button', { name: 'MCP 适配器', exact: true })).toBeVisible()
  await expect(sidebar.getByRole('button', { name: 'QQ 官方平台', exact: true })).toHaveCount(0)
  await expect(page.getByTestId('extension-adapter')).toHaveCount(0)
  for (const label of ['扩展适配器', '本体内置 · QQ', '从连接到回复']) {
    await expect(page.getByText(label, { exact: true })).toHaveCount(0)
  }
  await expect(page.getByTestId('qq-platform-card').getByRole('status')).toHaveText('未连接')
  await page.screenshot({
    path: info.outputPath('platform-adapters-desktop.png'),
    fullPage: true,
    animations: 'disabled',
  })
  await page.getByRole('textbox', { name: '搜索平台' }).fill('unmatched')
  await expect(page.getByText('没有匹配的适配器')).toBeVisible()
  await page.getByRole('button', { name: '清除搜索' }).click()
  await page.getByRole('link', { name: '管理连接', exact: true }).click()
  await expect(
    page.getByRole('heading', { name: 'QQ 官方平台', exact: true, level: 1 })
  ).toBeVisible()
  await expect(sidebar.getByRole('button', { name: '平台适配器', exact: true })).toHaveAttribute(
    'aria-current',
    'page'
  )
  await expect(page.getByRole('radio', { name: '扫码登录' })).toBeChecked()
  await expect(page.locator('.platform-page')).toHaveCount(0)
  await page.screenshot({
    path: info.outputPath('qq-connection-desktop.png'),
    fullPage: true,
    animations: 'disabled',
  })
  await page.getByRole('link', { name: '平台适配器', exact: true }).click()
  await expect(page).toHaveURL(/\/ui\/adapters$/)
})

test('平台状态失败可重试、不假报离线，窄屏深色可用', async ({ page }, info) => {
  await fixture(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.addInitScript(() => localStorage.setItem('neko-dark-mode', 'true'))
  await page.route('**/console/platform-adapters', (route) =>
    route.fulfill({ json: { adapters: [qqCatalog('unknown', true)] } })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters`)
  await expect(page.getByTestId('qq-platform-card').getByRole('status')).toHaveText('状态不可用')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({
    path: info.outputPath('platform-adapters-mobile-dark.png'),
    fullPage: true,
    animations: 'disabled',
  })
  await page.unroute('**/console/platform-adapters')
  await page.route('**/console/platform-adapters', (route) =>
    route.fulfill({ json: { adapters: [qqCatalog('connected')] } }))
  await page.unroute('**/console/adapters/qq-official')
  await page.route('**/console/adapters/qq-official', (route) =>
    route.fulfill({
      json: {
        state: 'connected',
        secret_configured: true,
        config: { app_id: '123', sandbox: false, revision: 1 },
        received: 12,
        sent: 8,
      },
    })
  )
  await page.getByRole('button', { name: '刷新状态', exact: true }).click()
  await expect(page.getByTestId('qq-platform-card').getByRole('status')).toHaveText('已连接')
  await page.getByRole('link', { name: '管理连接', exact: true }).click()
  await expect(
    page.getByRole('heading', { name: 'QQ 官方平台', exact: true, level: 1 })
  ).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({
    path: info.outputPath('qq-connection-mobile-dark.png'),
    fullPage: true,
    animations: 'disabled',
  })
})

test('扫码登录支持过期重试、取消和自动连接，不暴露密钥', async ({ page }, info) => {
  await fixture(page)
  let generation = 0
  let outcome = 'pending'
  let saved = false
  const cancellations: string[] = []
  const status = {
    id: 'qq-official',
    platform: 'qq_official',
    plugin_id: '@host:qq_official',
    state: 'stopped',
    error: '',
    last_inbound: '',
    received: 0,
    sent: 0,
    secret_configured: true,
    config: { app_id: '987654', sandbox: false, revision: 2 },
  }
  await page.route('**/console/adapters/qq-official/qr/start', (route) => {
    generation++
    return route.fulfill({
      json: {
        session_id: `qr-${generation}`,
        state: 'pending',
        expires_in: 300,
        image:
          'data:image/svg+xml;base64,' +
          Buffer.from(
            '<svg xmlns="http://www.w3.org/2000/svg" width="220" height="220"><rect width="220" height="220" fill="white"/><path d="M20 20h60v60H20zM140 20h60v60h-60zM20 140h60v60H20zM110 110h30v30h-30z" fill="black"/></svg>'
          ).toString('base64'),
      },
    })
  })
  await page.route('**/console/adapters/qq-official/qr/poll', (route) => {
    if (outcome === 'completed') { saved = true; status.state = 'connected' }
    return route.fulfill({
      json: {
        session_id: route.request().postDataJSON().session_id,
        state: outcome,
        ...(saved ? { status } : {}),
      },
    })
  })
  await page.route('**/console/adapters/qq-official/qr/cancel', (route) => {
    cancellations.push(route.request().postDataJSON().session_id)
    return route.fulfill({ json: { state: 'cancelled' } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters/qq-official`)
  await page.getByRole('button', { name: '生成登录二维码' }).click()
  await expect(page.getByRole('switch', { name: '随本体启动自动连接' })).toBeDisabled()
  await expect(page.getByRole('img', { name: 'QQ 官方机器人绑定二维码' })).toBeVisible()
  await expect(page.getByRole('button', { name: '启动连接', exact: true })).toHaveCount(0)
  await page.screenshot({ path: info.outputPath('qq-qr-pending.png'), fullPage: true })
  outcome = 'expired'
  await expect(page.getByRole('status').filter({ hasText: '二维码已过期' })).toBeVisible()
  await page.getByRole('button', { name: '重新生成二维码' }).click()
  await page.getByRole('button', { name: '取消扫码' }).click()
  await expect.poll(() => cancellations).toContain('qr-2')
  outcome = 'pending'
  await page.getByRole('button', { name: '重新生成二维码' }).click()
  await page.route('**/console/adapters/qq-official', (route) => route.fulfill({ json: status }))
  outcome = 'completed'
  await expect(page.getByRole('status').filter({ hasText: '扫码成功' })).toBeVisible()
  await expect(page.getByText('已配置 AppID：987654', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '启动连接', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '重新连接', exact: true })).toHaveCount(0)
  await expect(page.getByText('已连接', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '停止', exact: true })).toBeEnabled()
})

test('扫码服务失败可回退手动配置，离开子页取消待处理扫码', async ({ page }) => {
  await fixture(page)
  await page.route('**/console/adapters/qq-official/qr/start', (route) =>
    route.fulfill({ status: 400, json: { detail: { code: 'qq_qr_unavailable' } } })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters/qq-official`)
  await page.getByRole('button', { name: '生成登录二维码' }).click()
  await expect(
    page.getByText('暂时无法连接 QQ 扫码服务，请重新生成二维码或使用手动配置。', { exact: true })
  ).toBeVisible()
  await page.getByText('手动配置', { exact: true }).click()
  await expect(page.getByRole('textbox', { name: 'AppID', exact: true })).toBeVisible()
  await page.getByText('扫码登录', { exact: true }).click()
  await page.route('**/console/adapters/qq-official/qr/start', (route) =>
    route.fulfill({ json: { session_id: 'leave-session', state: 'pending' } })
  )
  await page.route('**/console/adapters/qq-official/qr/poll', (route) =>
    route.fulfill({ json: { session_id: 'leave-session', state: 'pending' } })
  )
  let cancelled = false
  await page.route('**/console/adapters/qq-official/qr/cancel', (route) => {
    cancelled = true
    return route.fulfill({ json: { state: 'cancelled' } })
  })
  await page.getByRole('button', { name: '生成登录二维码' }).click()
  await expect(page.getByRole('button', { name: '取消扫码' })).toBeVisible()
  await page.getByRole('link', { name: '平台适配器', exact: true }).click()
  await expect.poll(() => cancelled).toBe(true)
})


test('自动连接失败保留已保存凭据，可直接重连并显示具体拒收原因', async ({ page }) => {
  await fixture(page)
  const status = {
    id: 'qq-official', platform: 'qq_official', plugin_id: '@host:qq_official',
    state: 'stopped', error: '', last_inbound: '', received: 0, sent: 0,
    secret_configured: false, config: { app_id: '', sandbox: false, revision: 0 },
    invalid_fields: [] as string[], last_delivery: '',
  }
  await page.route('**/console/adapters/qq-official', (route) => route.fulfill({ json: status }))
  await page.route('**/console/adapters/qq-official/qr/start', (route) =>
    route.fulfill({ json: { session_id: 'retry-test', state: 'pending' } }))
  await page.route('**/console/adapters/qq-official/qr/poll', (route) => {
    Object.assign(status, {
      state: 'error', error: 'nekopower_disabled', secret_configured: true,
      config: { app_id: '987654', sandbox: false, revision: 1 },
    })
    return route.fulfill({ json: { session_id: 'retry-test', state: 'completed', status } })
  })
  let starts = 0
  await page.route('**/console/adapters/qq-official/start', (route) => {
    starts++
    Object.assign(status, { state: 'connected', error: '', received: 1,
      last_inbound: 'invalid_identifiers', invalid_fields: ['external_message_id'],
      last_delivery: 'QQOpenPlatformAPIError:40054002' })
    return route.fulfill({ json: status })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters/qq-official`)
  await expect(page.getByRole('button', { name: '启动连接', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '重新连接', exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: '生成登录二维码' }).click()
  await expect(page.getByRole('status').filter({ hasText: '扫码成功，凭据已保存，但连接失败' })).toBeVisible()
  expect(starts).toBe(0)
  await expect(page.getByText('已配置 AppID：987654', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '重新连接', exact: true }).click()
  await expect(page.locator('.page-heading .el-tag')).toHaveText('已连接')
  expect(starts).toBe(1)
  await expect(page.getByText('消息标识无效，未进入回复流程：消息 ID', { exact: true })).toBeVisible()
  await expect(page.getByText('QQOpenPlatformAPIError:40054002', { exact: true })).toBeVisible()
})


test('自动连接开关独立保存、刷新保留且不打断当前连接', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 1080 })
  const { preferenceWrites, connectionCalls } = await fixture(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters/qq-official`)
  const toggle = page.getByRole('switch', { name: '随本体启动自动连接' })
  await expect(toggle).not.toBeChecked()
  await expect(toggle).toBeEnabled()
  await page.locator('.auto-connect-setting .el-switch').click()
  await expect(toggle).toBeChecked()
  expect(preferenceWrites).toEqual([{ auto_connect: true, revision: 1 }])
  expect(connectionCalls).toEqual([])
  await page.reload()
  await expect(toggle).toBeChecked()
  expect(connectionCalls).toEqual([])
  await page.getByRole('button', { name: '重新连接', exact: true }).click()
  await expect(page.locator('.page-heading .el-tag')).toHaveText('已连接')
  await expect(toggle).toBeEnabled()
  await page.locator('.auto-connect-setting .el-switch').click()
  await expect(toggle).not.toBeChecked()
  await expect(page.locator('.page-heading .el-tag')).toHaveText('已连接')
  expect(preferenceWrites[1]).toEqual({ auto_connect: false, revision: 2 })
  expect(connectionCalls).toEqual(['start'])
  await page.reload()
  await expect(toggle).not.toBeChecked()
  await expect(page.locator('.page-heading .el-tag')).toHaveText('已连接')
  await page.screenshot({ path: info.outputPath('qq-auto-connect.png'), fullPage: true })
})

test('自动连接保存失败不假报成功，未保存配置禁用开关', async ({ page }) => {
  await fixture(page)
  await page.route('**/console/adapters/qq-official/auto-connect', (route) =>
    route.fulfill({ status: 409, json: { detail: { code: 'settings_changed_reload' } } })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters/qq-official`)
  const toggle = page.getByRole('switch', { name: '随本体启动自动连接' })
  await expect(toggle).toBeEnabled()
  await page.locator('.auto-connect-setting .el-switch').click()
  await expect(page.getByText('配置已在其他页面修改，请重新加载后再保存。', { exact: true })).toBeVisible()
  await expect(toggle).not.toBeChecked()
  await page.getByText('手动配置', { exact: true }).click()
  await page.getByRole('textbox', { name: 'AppID', exact: true }).fill('987654')
  await expect(toggle).toBeDisabled()
})


for (const outcome of ['bound', 'identity_unavailable', 'unknown']) {
  test(`扫码自动绑定主人与结果区分：${outcome}`, async ({ page }, info) => {
    await fixture(page)
    if (outcome === 'unknown') await page.setViewportSize({ width: 480, height: 980 })
    let completed = false
    let ready = false
    const starts: Record<string, unknown>[] = []
    const status = {
      id: 'qq-official', platform: 'qq_official', plugin_id: '@host:qq_official',
      state: 'stopped', error: '', last_inbound: '', received: 0, sent: 0,
      secret_configured: true,
      config: { app_id: '987654', sandbox: false, revision: 2, auto_connect: false },
    }
    await page.route('**/console/adapters/qq-official', (route) => route.fulfill({ json: status }))
    await page.route('**/console/adapters/qq-official/qr/start', (route) => {
      starts.push(route.request().postDataJSON())
      return route.fulfill({ json: { session_id: 'owner-qr', state: 'pending' } })
    })
    await page.route('**/console/adapters/qq-official/qr/poll', (route) => {
      expect(route.request().postDataJSON()).toEqual({ session_id: 'owner-qr' })
      if (!ready) return route.fulfill({ json: { session_id: 'owner-qr', state: 'pending' } })
      completed = true
      status.state = 'connected'
      return route.fulfill({ json: {
        session_id: 'owner-qr', state: 'completed', owner_binding: outcome, status,
      } })
    })
    await page.goto(`${PREVIEW_ORIGIN}/ui/adapters/qq-official`)
    await expect(page.getByRole('checkbox', { name: '将扫码账号绑定为 NEKO 主人' })).toHaveCount(0)
    await expect(page.getByText('请使用你本人的 QQ 扫码。', { exact: false })).toBeVisible()
    await page.getByRole('button', { name: '生成登录二维码' }).click()
    await expect.poll(() => starts).toEqual([{ revision: 2 }])
    ready = true
    await expect.poll(() => completed).toBe(true)
    const message = outcome === 'bound'
      ? '扫码账号已绑定为 NEKO 主人，无需再发送配对码。'
      : outcome === 'identity_unavailable'
        ? '机器人凭据已保存，但扫码未返回有效用户身份，未绑定主人。请重新扫码或使用本体身份配对。'
        : '机器人凭据已保存，但主人绑定结果暂时无法确认。请在本体身份设置中核对，勿将连接成功视为绑定成功。'
    await expect(page.getByText(message, { exact: true })).toBeVisible()
    if (outcome !== 'bound') await expect(page.getByText('扫码账号已绑定为 NEKO 主人，无需再发送配对码。', { exact: true })).toHaveCount(0)
    await expect(page.getByText('已连接', { exact: true })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.screenshot({ path: info.outputPath(`qq-owner-${outcome}.png`), fullPage: true })
  })
}


test('后端注册的其他平台自动出现在总览并使用通用子页', async ({ page }) => {
  await fixture(page)
  let status = { ...qqCatalog(), id: 'example-platform', platform: 'example', name: '示例平台', mark: 'EX', description: '测试平台', capabilities: ['text'] }
  await page.route('**/console/platform-adapters', (route) => route.fulfill({ json: { adapters: [qqCatalog(), status] } }))
  await page.route('**/console/platform-adapters/example-platform', (route) => route.fulfill({ json: status }))
  await page.route('**/console/platform-adapters/example-platform/start', (route) => {
    status = { ...status, state: 'connected' }
    return route.fulfill({ json: status })
  })
  await page.route('**/console/platform-adapters/example-platform/stop', (route) => {
    status = { ...status, state: 'stopped' }
    return route.fulfill({ json: status })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters`)
  await expect(page.getByTestId('ex-platform-card')).toBeVisible()
  await page.getByRole('textbox', { name: '搜索平台' }).fill('示例')
  await expect(page.getByTestId('qq-platform-card')).toHaveCount(0)
  await page.getByTestId('ex-platform-card').getByRole('link', { name: '管理连接' }).click()
  await expect(page).toHaveURL(/adapters\/example-platform$/)
  await expect(page.getByRole('heading', { name: '示例平台', level: 1 })).toBeVisible()
  await page.getByRole('button', { name: '连接', exact: true }).click()
  await expect(page.getByRole('status')).toHaveText('已连接')
  await page.getByRole('button', { name: '断开连接', exact: true }).click()
  await expect(page.getByRole('status')).toHaveText('未连接')
})

test('平台目录请求失败不会把旧连接状态当成当前状态', async ({ page }) => {
  await fixture(page)
  let fail = false
  await page.route('**/console/platform-adapters', (route) => fail
    ? route.fulfill({ status: 503, json: {} })
    : route.fulfill({ json: { adapters: [qqCatalog('connected')] } }))
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters`)
  await expect(page.getByTestId('qq-platform-card').getByRole('status')).toHaveText('已连接')
  fail = true
  await page.getByRole('button', { name: '刷新状态', exact: true }).click()
  await expect(page.getByTestId('qq-platform-card').getByRole('status')).toHaveText('状态不可用')
  fail = false
  await page.getByRole('button', { name: '刷新状态', exact: true }).click()
  await expect(page.getByTestId('qq-platform-card').getByRole('status')).toHaveText('已连接')
})

test('plugin summary failure survives platform polling and refresh retries both catalogs', async ({ page }) => {
  await fixture(page)
  let pluginFailed = true
  let pluginReads = 0
  let platformReads = 0
  await page.route('**/plugins?*', route => {
    pluginReads++
    return pluginFailed
      ? route.fulfill({ status: 503, json: { detail: 'unavailable' } })
      : route.fulfill({ json: { plugins: [adapter], message: '' } })
  })
  await page.route('**/console/platform-adapters', route => {
    platformReads++
    return route.fulfill({ json: { adapters: [qqCatalog()] } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/adapters`)
  await page.getByPlaceholder('搜索平台').fill(adapter.name)
  const warning = page.locator('.platform-page .el-alert')
  await expect(warning).toBeVisible()
  const initialReads = platformReads
  await expect.poll(() => platformReads, { timeout: 10000 }).toBeGreaterThan(initialReads)
  await expect(warning).toBeVisible()
  await expect(page.getByText('没有匹配的适配器')).toHaveCount(0)
  const failedReads = pluginReads
  pluginFailed = false
  await page.getByRole('button', { name: '刷新状态', exact: true }).click()
  await expect.poll(() => pluginReads).toBeGreaterThan(failedReads)
  await expect(page.locator('.platform-card').getByRole('heading', { name: adapter.name })).toBeVisible()
  await expect(warning).toHaveCount(0)
})
