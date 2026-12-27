/// <reference types="vitest/config" />
import { readFileSync } from 'node:fs'
import { fileURLToPath, URL } from 'node:url'

import { defineConfig, type Plugin, type ProxyOptions } from 'vite'
import vue from '@vitejs/plugin-vue'
import vueDevTools from 'vite-plugin-vue-devtools'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import {
  extractNekoUiAgency,
  extractNekoUiBlackgold,
  extractNekoUiCore,
  extractNekoUiFloatbarScript,
  extractNekoUiIconMotion,
  extractNekoUiPaw,
} from './src/assets/styles/nekoUiExtract.mjs'
import { nekoIconsPlugin } from './src/assets/icons/nekoIcons.mjs'

const NEKO_UI_CSS_PATH = fileURLToPath(new URL('../../static/css/neko-ui.css', import.meta.url))
const NEKO_UI_JS_PATH = fileURLToPath(new URL('../../static/neko-ui.js', import.meta.url))
const NEKO_UI_ASSETS_DIR = fileURLToPath(new URL('../../static/assets/ui', import.meta.url))
// 事务所头像用的小猫图（首页任务小窗那一套）
const NEKO_HUD_FAMILIARS_DIR = fileURLToPath(new URL('../../static/assets/familiars/hud', import.meta.url))
// 同一只朴素的小猫，大三倍：选种类的舞台和种类页用
const NEKO_STAGE_FAMILIARS_DIR = fileURLToPath(new URL('../../static/assets/familiars/stage', import.meta.url))
const VIRTUAL_NEKO_UI_ID = 'virtual:neko-ui-core.css'
const RESOLVED_VIRTUAL_NEKO_UI_ID = `\0${VIRTUAL_NEKO_UI_ID}`
const VIRTUAL_NEKO_BLACKGOLD_ID = 'virtual:neko-ui-blackgold.css'
const RESOLVED_VIRTUAL_NEKO_BLACKGOLD_ID = `\0${VIRTUAL_NEKO_BLACKGOLD_ID}`
const VIRTUAL_NEKO_PAW_ID = 'virtual:neko-ui-paw.css'
const RESOLVED_VIRTUAL_NEKO_PAW_ID = `\0${VIRTUAL_NEKO_PAW_ID}`
// 事务所（src/agency/）用的按钮、她的气泡、使魔的头像和牌子、代码块：跟着那一组页面加载，不进首屏
const VIRTUAL_NEKO_AGENCY_ID = 'virtual:neko-ui-agency.css'
const RESOLVED_VIRTUAL_NEKO_AGENCY_ID = `\0${VIRTUAL_NEKO_AGENCY_ID}`
// 图标动效（悬停、聚焦、按下时图标动一下）：不进首屏，src/main.ts 等第一次指针移动或按键时再加载
const VIRTUAL_NEKO_ICON_MOTION_ID = 'virtual:neko-ui-icon-motion.css'
const RESOLVED_VIRTUAL_NEKO_ICON_MOTION_ID = `\0${VIRTUAL_NEKO_ICON_MOTION_ID}`
// 浮动滚动条的脚本：从 static/neko-ui.js 切出「浮动滚动条」「悬停滚动」两节，和主程序跑同一份代码（样子在 virtual:neko-ui-core.css 里）
const VIRTUAL_NEKO_FLOATBAR_ID = 'virtual:neko-floatbar.js'
const RESOLVED_VIRTUAL_NEKO_FLOATBAR_ID = `\0${VIRTUAL_NEKO_FLOATBAR_ID}`

const sameFile = (a: string, b: string) => a.replace(/\\/g, '/') === b.replace(/\\/g, '/')

function nekoUiCorePlugin(): Plugin {
  return {
    name: 'neko-ui-core',
    resolveId(id) {
      if (id === VIRTUAL_NEKO_UI_ID) return RESOLVED_VIRTUAL_NEKO_UI_ID
      if (id === VIRTUAL_NEKO_BLACKGOLD_ID) return RESOLVED_VIRTUAL_NEKO_BLACKGOLD_ID
      if (id === VIRTUAL_NEKO_PAW_ID) return RESOLVED_VIRTUAL_NEKO_PAW_ID
      if (id === VIRTUAL_NEKO_ICON_MOTION_ID) return RESOLVED_VIRTUAL_NEKO_ICON_MOTION_ID
      if (id === VIRTUAL_NEKO_AGENCY_ID) return RESOLVED_VIRTUAL_NEKO_AGENCY_ID
      if (id === VIRTUAL_NEKO_FLOATBAR_ID) return RESOLVED_VIRTUAL_NEKO_FLOATBAR_ID
      return null
    },
    load(id) {
      if (id === RESOLVED_VIRTUAL_NEKO_FLOATBAR_ID) {
        this.addWatchFile(NEKO_UI_JS_PATH)
        return extractNekoUiFloatbarScript(readFileSync(NEKO_UI_JS_PATH, 'utf8'))
      }
      if (
        id !== RESOLVED_VIRTUAL_NEKO_UI_ID &&
        id !== RESOLVED_VIRTUAL_NEKO_BLACKGOLD_ID &&
        id !== RESOLVED_VIRTUAL_NEKO_PAW_ID &&
        id !== RESOLVED_VIRTUAL_NEKO_AGENCY_ID &&
        id !== RESOLVED_VIRTUAL_NEKO_ICON_MOTION_ID
      ) {
        return null
      }
      this.addWatchFile(NEKO_UI_CSS_PATH)
      const source = readFileSync(NEKO_UI_CSS_PATH, 'utf8')
      if (id === RESOLVED_VIRTUAL_NEKO_BLACKGOLD_ID) {
        return extractNekoUiBlackgold(source)
      }
      if (id === RESOLVED_VIRTUAL_NEKO_PAW_ID) {
        return extractNekoUiPaw(source)
      }
      if (id === RESOLVED_VIRTUAL_NEKO_AGENCY_ID) {
        return extractNekoUiAgency(source)
      }
      if (id === RESOLVED_VIRTUAL_NEKO_ICON_MOTION_ID) {
        return extractNekoUiIconMotion(source)
      }
      return extractNekoUiCore(source, { assetPrefix: '@neko-ui-assets' })
    },
    handleHotUpdate(ctx) {
      let ids: string[]
      if (sameFile(ctx.file, NEKO_UI_CSS_PATH)) {
        ids = [
          RESOLVED_VIRTUAL_NEKO_UI_ID,
          RESOLVED_VIRTUAL_NEKO_BLACKGOLD_ID,
          RESOLVED_VIRTUAL_NEKO_PAW_ID,
          RESOLVED_VIRTUAL_NEKO_ICON_MOTION_ID,
          RESOLVED_VIRTUAL_NEKO_AGENCY_ID,
        ]
      } else if (sameFile(ctx.file, NEKO_UI_JS_PATH)) {
        // Nothing accepts this update, so the page reloads instead of installing the listeners twice.
        ids = [RESOLVED_VIRTUAL_NEKO_FLOATBAR_ID]
      } else {
        return
      }
      const invalidated = ids
        .map((modId) => ctx.server.moduleGraph.getModuleById(modId))
        .filter((mod): mod is NonNullable<typeof mod> => Boolean(mod))
      for (const mod of invalidated) {
        ctx.server.moduleGraph.invalidateModule(mod)
      }
      return invalidated.length ? invalidated : undefined
    },
  }
}

function nekoPawAutoImportPlugin(): Plugin {
  return {
    name: 'neko-paw-auto-import',
    transform(code, id) {
      if (isVitest || id.includes('node_modules') || !id.endsWith('.vue')) return null
      // Runs after @vitejs/plugin-vue compiles SFC -> JS; inspect SFC source so
      // template classes (`nk-pawmark`/`nk-check`) and `<style>` uses (`--nk-paw-mask`)
      // both auto-load paw styles with zero manual imports.
      let raw = code
      try {
        raw = readFileSync(id, 'utf8')
      } catch {
        raw = code
      }
      if (/\bnk-(?:pawmark|check)\b/.test(raw)) {
        // Append ESM imports at EOF (imports hoist) so earlier SFC lines keep 1:1 source-map line numbers.
        return {
          code: `${code}\nimport '${VIRTUAL_NEKO_PAW_ID}';\nimport '@/assets/styles/el-skins/pawmark.css';\n`,
          map: null,
        }
      }
      if (/--nk-paw(?:-shadow)?-mask/.test(raw)) {
        return {
          code: `${code}\nimport '${VIRTUAL_NEKO_PAW_ID}';\n`,
          map: null,
        }
      }
      return null
    },
  }
}

// Element Plus 按需控件皮肤共置表：随 unplugin-vue-components 自动导入的组件样式一起打包，
// 零手工 import、零 FOUC，同时避免未在首屏使用的控件皮肤拖累冷启动 CSS 预算。
const NEKO_EL_COMPONENT_SKINS: Record<string, string | string[]> = {
  ElSwitch: [VIRTUAL_NEKO_PAW_ID, '@/assets/styles/el-skins/switch.css'],
  ElCheckbox: [VIRTUAL_NEKO_PAW_ID, '@/assets/styles/el-skins/checkbox.css'],
  ElCheckboxGroup: [VIRTUAL_NEKO_PAW_ID, '@/assets/styles/el-skins/checkbox.css'],
  ElRadio: '@/assets/styles/el-skins/radio.css',
  ElRadioGroup: '@/assets/styles/el-skins/radio.css',
  ElRadioButton: '@/assets/styles/el-skins/segmented.css',
  ElCheckboxButton: '@/assets/styles/el-skins/segmented.css',
  ElCard: '@/assets/styles/el-skins/card.css',
  ElTable: '@/assets/styles/el-skins/table.css',
  ElTableColumn: '@/assets/styles/el-skins/table.css',
  ElTabs: '@/assets/styles/el-skins/tabs.css',
  ElTabPane: '@/assets/styles/el-skins/tabs.css',
  ElSelect: '@/assets/styles/el-skins/select.css',
  ElOption: '@/assets/styles/el-skins/select.css',
  ElDrawer: '@/assets/styles/el-skins/drawer.css',
  ElTag: '@/assets/styles/el-skins/tag.css',
  ElAlert: '@/assets/styles/el-skins/alert.css',
  ElDescriptions: '@/assets/styles/el-skins/descriptions.css',
  ElDescriptionsItem: '@/assets/styles/el-skins/descriptions.css',
}

function createNekoElementPlusResolvers() {
  const baseResolvers = ElementPlusResolver({ importStyle: elementPlusImportStyle })
  const list = Array.isArray(baseResolvers) ? baseResolvers : [baseResolvers]
  return list.map((resolver) => {
    if (typeof resolver !== 'object' || resolver.type !== 'component') return resolver
    return {
      ...resolver,
      async resolve(name: string) {
        const resolved = await resolver.resolve(name)
        const skin = NEKO_EL_COMPONENT_SKINS[name]
        if (!resolved || typeof resolved === 'string' || !skin || !elementPlusImportStyle) {
          return resolved
        }
        const existing = Array.isArray(resolved.sideEffects)
          ? resolved.sideEffects
          : resolved.sideEffects
            ? [resolved.sideEffects]
            : []
        const extra = Array.isArray(skin) ? skin : [skin]
        return {
          ...resolved,
          sideEffects: [...existing, ...extra],
        }
      },
    }
  })
}

const BACKEND_TARGET = process.env.VITE_BACKEND_URL || 'http://localhost:48916'
const isVitest = process.env.VITEST === 'true'
const elementPlusImportStyle = isVitest ? false : 'css'

// 提取代理目标的 hostname 用于运行时检测
// 当 API_BASE_URL 为空（通过 Vite 代理）时，前端需要知道代理目标是本地还是远程
let PROXY_TARGET_HOSTNAME = 'localhost'
let BACKEND_ORIGIN = 'http://localhost:48916'
try {
  PROXY_TARGET_HOSTNAME = new URL(BACKEND_TARGET).hostname
  BACKEND_ORIGIN = new URL(BACKEND_TARGET).origin
} catch {
  // 解析失败，假定为本地
  PROXY_TARGET_HOSTNAME = 'localhost'
}

function rewriteSameOriginProxyHeader(
  proxyReq: { setHeader: (name: string, value: string) => void },
  req: { headers: { origin?: string | string[]; host?: string } },
): void {
  const rawOrigin = Array.isArray(req.headers.origin)
    ? req.headers.origin[0]
    : req.headers.origin
  if (!rawOrigin || !req.headers.host) return
  let sameOrigin = false
  try {
    const parsedOrigin = new URL(rawOrigin)
    sameOrigin =
      (parsedOrigin.protocol === 'http:' || parsedOrigin.protocol === 'https:') &&
      parsedOrigin.host === req.headers.host
  } catch {
    sameOrigin = false
  }
  if (sameOrigin) proxyReq.setHeader('origin', BACKEND_ORIGIN)
}

type ViteProxyServer = Parameters<NonNullable<ProxyOptions['configure']>>[0]

function attachSameOriginProxy(proxy: ViteProxyServer, includeWs: boolean): void {
  proxy.on('proxyReq', (proxyReq, req) => {
    rewriteSameOriginProxyHeader(proxyReq, req)
  })
  if (includeWs) {
    proxy.on('proxyReqWs', (proxyReq, req) => {
      rewriteSameOriginProxyHeader(proxyReq, req)
    })
  }
}

// 组件测试普遍用 `app.component('el-tabs', stub)` 之类的全局桩替掉 Element Plus，
// 断言再去查桩渲染出的标记（如 data-tab-name）。ElementPlusResolver 会把模板里的
// <el-tabs> 编译成显式 `import { ElTabs } from 'element-plus'`，直接绕过全局注册，
// 于是桩失效、断言落空。测试环境关掉自动导入，让模板回到全局解析。
const autoImportComponents = isVitest
  ? []
  : [
      Components({
        dts: false,
        resolvers: createNekoElementPlusResolvers(),
      }),
    ]

// https://vite.dev/config/
export default defineConfig({
  base: '/ui/',
  define: {
    // 注入代理目标的 hostname，用于运行时检测本地/远程后端
    __VITE_PROXY_TARGET_HOSTNAME__: JSON.stringify(PROXY_TARGET_HOSTNAME)
  },
  plugins: [
    nekoUiCorePlugin(),
    // 图标登记表（static/avatar/avatar-ui-icons.js）→ virtual:neko-icons，组件是 src/components/common/NekoIcon.vue
    nekoIconsPlugin(),
    vue(),
    nekoPawAutoImportPlugin(),
    ...autoImportComponents,
    vueDevTools(),
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
      '@neko-ui-assets': NEKO_UI_ASSETS_DIR,
      '@neko-hud-familiars': NEKO_HUD_FAMILIARS_DIR,
      '@neko-stage-familiars': NEKO_STAGE_FAMILIARS_DIR,
    },
  },
  test: {
    // 每个测试文件跑完，取消它留下的定时器
    setupFiles: ['./src/test/leftoverTimers.ts'],
  },
  build: {
    rolldownOptions: {
      output: {
        // Give immutable stylesheets a fresh URL after fixing their MIME type.
        assetFileNames: asset => asset.names.some(name => name.endsWith('.css'))
          ? 'assets/[name]-css2-[hash][extname]'
          : 'assets/[name]-[hash][extname]',
        codeSplitting: {
          groups: [
            // Both libraries load at startup. Keep their shared dependencies
            // together and independently cacheable from the application code.
            {
              name: 'shell-vendor',
              test: /[\\/]node_modules[\\/](?:vue-router|element-plus[\\/]es[\\/]components[\\/]message)[\\/]/,
            },
            { name: 'locale-base', test: /[\\/]i18n[\\/]index\.ts$/ },
            // The routes and App's optional dialogs share most preload URLs.
            // Emit one Vite dependency map while keeping the dialogs lazy.
            { name: 'app-shell', test: /[\\/]src[\\/](?:App\.vue|router[\\/]index\.ts)$/ },
            // The same for the look of the buttons: nearly every page has one, and which of the first
            // two stylesheets it lands in would change with who else shares it.
            { name: 'el-button', test: /[\\/]element-plus[\\/](?:theme-chalk[\\/](?:src[\\/])?el-button\.css|es[\\/]components[\\/]button[\\/]style)/ },
          ],
        },
      },
    },
  },
  server: {
    port: 5173,
    fs: {
      // 放行 Hosted runtime 共享 SDK 以及主仓「晴窗与星辉」设计底座与折光材质。
      allow: [
        '..',
        fileURLToPath(new URL('../../node_modules', import.meta.url)),
        fileURLToPath(new URL('../../static/plugin-ui-sdk', import.meta.url)),
        fileURLToPath(new URL('../../static/css', import.meta.url)),
        fileURLToPath(new URL('../../static/assets/ui', import.meta.url)),
        NEKO_HUD_FAMILIARS_DIR,
        NEKO_STAGE_FAMILIARS_DIR,
      ],
    },
    proxy: {
      // Hosted surfaces open the main model-settings page through the parent
      // bridge. Keep this exact SPA-external route on the backend in dev.
      '^/api_key(?:\\?.*)?$': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false
      },
      // Hosted document parsing uses a deliberately narrow API proxy. Do not
      // expose the entire /api namespace through the plugin-manager dev server.
      '/api/documents': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false
      },
      '/api/model-config': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false
      },
      // 代理所有插件服务器 API 请求
      '/plugin-ui-sdk/': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false
      },
      '^/plugin-projects(?:/.*)?(?:\\?.*)?$': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false,
      },
      '/plugin/': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false,
        ws: true,
        // Match the /market/ policy: rewrite Origin on HTTP & WS upgrades only
        // when the request came same-origin from this Vite dev server, keeping
        // cross-origin / null-origin rejections intact on the backend.
        configure: (proxy) => {
          attachSameOriginProxy(proxy, true)
        },
      },
      '^/plugin-consent(?:/.*)?(?:\\?.*)?$': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false,
      },
      '^/plugin-permissions(?:/.*)?(?:\\?.*)?$': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false,
      },
      // Market Bridge API endpoints only. Keep the SPA route /market on Vite.
      '^/market/(status|bridge-token|pair-code|install|installed|override-confirmation|takeover-confirmation|token-exchange|download-preferences|download-history/reset|catalog(?:/.*)?|oauth(?:/.*)?|tasks(?:/.*)?|knowledge(?:/.*)?|submissions(?:/.*)?|feedback(?:/(?:mark-read|avatars))?|conversations/plugins/.*)(?:\\?.*)?$': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false,
        // The bridge accepts only same-origin local pages. A request from the
        // manager page this server serves reaches the backend as same-origin,
        // so the backend never has to trust the Vite port. Only that page's
        // own requests are rewritten: one another local site sends here
        // cross-origin keeps its Origin and is refused by the backend.
        configure: (proxy) => {
          attachSameOriginProxy(proxy, false)
        },
      },
      // 只代理精确匹配 /plugins 的 API 请求（不带路径参数）
      // 使用 bypass 函数区分 API 请求和前端路由
      // 只代理带有 Accept: application/json 的请求（API 请求）
      '^/plugins$': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false,
        bypass(req, res, options) {
          // 检查是否是 API 请求（通过 Accept 头判断）
          const acceptHeader = req.headers.accept || ''
          const method = req.method || 'GET'
          // 如果是 API 请求（包含 application/json），则代理
          // 或者是非 GET 请求（POST/PUT/DELETE 通常是 API 调用）
          if (acceptHeader.includes('application/json') || (method !== 'GET' && method !== 'HEAD')) {
            return null // 继续代理
          }
          // 否则返回原路径，让 Vite 处理（前端路由）
          return req.url
        }
      },
      '/server': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false
      },
      '/health': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false
      },
      // What the pages about the task agents read and change; the backend
      // passes it on to the agent process. A change sent from this dev
      // server carries its own origin, which the backend does not trust:
      // start the backend with NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS set to
      // this server's address to save settings from here.
      '^/console/': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false
      },
      // CSRF token bootstrap used by the shared mutation request interceptor.
      '^/security/csrf-token(?:\\?.*)?$': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false
      },
      '/available': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false
      },
      // WebSocket 代理
      '/ws': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        secure: false,
        ws: true, // 启用 WebSocket 代理
        configure: (proxy, _options) => {
          let suppressedErrorCount = 0
          // 处理 WebSocket 代理错误，避免在连接关闭后继续写入
          proxy.on('error', (err, _req, _res) => {
            // 忽略常见的 WebSocket 关闭错误
            if (err.message && (
              err.message.includes('socket has been ended') ||
              err.message.includes('ECONNRESET') ||
              err.message.includes('EPIPE')
            )) {
              suppressedErrorCount++
              if (process.env.DEBUG || suppressedErrorCount % 10 === 0) {
                console.debug(
                  `[Vite] WebSocket connection closed (suppressed ${suppressedErrorCount} times):`,
                  err.message
                )
              }
              return
            }
            console.error('[Vite] WebSocket proxy error:', err.message)
          })
          
          proxy.on('close', () => {
            // 连接关闭时的清理
          })
        }
      }
    }
  }
})
