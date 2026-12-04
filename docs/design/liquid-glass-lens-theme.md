# Liquid Glass · Lens 主题包

把 [design-systems](https://github.com/ruiqichenbiec/design-systems) 项目里「透镜 Lens」体系的液态玻璃配方，移植成 N.E.K.O 的 v2 主题包。源码在 [`assets/themes/liquid-glass-lens/`](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/assets/themes/liquid-glass-lens)，成品是 [`assets/themes/liquid-glass-lens.zip`](https://github.com/Project-N-E-K-O/N.E.K.O/blob/main/assets/themes/liquid-glass-lens.zip)。

![Light (day scene)](https://raw.githubusercontent.com/Project-N-E-K-O/N.E.K.O/main/assets/themes/liquid-glass-lens/docs/lens-light.png)

![Dark (ocean scene)](https://raw.githubusercontent.com/Project-N-E-K-O/N.E.K.O/main/assets/themes/liquid-glass-lens/docs/lens-dark.png)

## Lens 配方 → N.E.K.O 参数映射

Lens 的「厚玻璃」材质参数（refraction .90 / fog .24 / dispersion .65）拆到 N.E.K.O 主题包的字段上：

| Lens 概念 | Lens 值 | N.E.K.O 字段 | 本主题值 |
| --- | --- | --- | --- |
| 折射（CSS 回退面） | `backdrop-filter: blur(10px) saturate(1.3)` | `glass.filter`（浅）/ `chat.blur`（基础模式常驻） | `blur(18px) saturate(130%) brightness(105%) contrast(96%)` / `blur(14px)` |
| 雾化 | fog .24 | `chat.tint` + 半透明填充 | `rgba(255,255,255,0.10)` tint + 0.5 上下 alpha 的面填充 |
| 表面底色 | `--lg-surface-fallback: rgba(245,250,255,.30)` | `glass.panel_tint` | `rgba(247,251,255,0.30)`（RGB 对齐 Lens shader tint `[.97,.985,1]`） |
| 色散（暖左上/冷右下） | dispersion .65 | `glass.dispersion` | `0.65`（浅/深） |
| 边缘厚度（窄方向反光） | 厚材质 + `--lg-surface-shadow` 内侧白线 | `glass.thickness` + `chat.shadow` | `0.85` + `inset 0 1px 0 white(.55), 0 12px 24px -12px` |
| 镜深（内透镜辉光） | 厚材质 refraction .90 | `glass.lens` | `0.90`（浅/深） |
| 宽弱环境反射 + 指针跟随高光 | pointer light | `glass.ambient` / `glass.specular` | `0.24` / `0.30` |
| 弹性动效 | `--lg-ease-spring` | （主题包不控制缓动） | 主题侧以 13s `neko-package-glass` 扫掠动画代替 |
| 主题色 | `#2875ed` / `#2576e8` | `chrome.accent` / `message.link` | `#2875ed` / `#2576e8` |
| 文字 | `#22252b` / `#6b7079` | `assistant-bubble.text` / `composer.placeholder` | 同值 |
| 白昼 / 深海场景 | `#cfdeed` / `#193f64` | `chat.gradient` + 各填充 | 青→桃（浅）/ 蓝→靛（深）渐变环境 |
| 面板圆角 | `--lg-radius-panel: 34px` | `chat.panel_radius` + `corner_style` | `30px` + `continuous`（方圆） |

React 前端包含一套 **Lens 风格的 WebGL2 实折射渲染器**（见下节「WebGL 实折射档」），覆盖折射、色散、菲涅尔与指针高光等核心效果，但不是 Lens 引擎及其全部材质能力的逐字移植。支持的主题字段会映射到渲染器；其余 CSS 材质效果仍由主题样式层负责。不支持 WebGL2 或关闭开关时，自动回落到本主题包的 CSS 玻璃层。

## 两档效果

主题包字段分成两档渲染（见 [theme-packages 文档](/plugins/theme-packages)）：

- **不勾选「高级玻璃效果」**：仍是一块磨砂厚玻璃——`chat.blur` 常驻 `blur(14px)`，镜深/边缘厚度/色散不受开关限制，只是动效层收起。
- **勾选后**：折射 filter（blur+saturate+brightness+contrast）、面板/气泡独立模糊、对角扫掠、中心焦散、指针跟随高光、噪点、9s 呼吸辉光全部开启。

## 构建与预览

```bash
# 从源码 JSON 重新打包（字节级可复现，输出 sha256）
python3 assets/themes/liquid-glass-lens/build.py

# 先重建 ZIP，再生成 preview.html（内嵌渲染后的 stylesheet + 代表性合成公式快照）
python3 assets/themes/liquid-glass-lens/build.py --preview
```

- 源码：`assets/themes/liquid-glass-lens/assets/neko/ui/*.json`（21 个资源文件，浅/深两套各 95 个变量）。
- `build.py` 只打包 `manifest.json` + `assets/neko/ui/*.json`；`preview.html`、`docs/` 不会进包。
- `preview.html` 用浏览器直接打开即可看 CSS 材质（浅/深切换按钮 + 指针跟随高光）。`--preview` 会先重建 ZIP，避免读取旧包；其中的合成公式是 `frontend/react-neko-chat/src/styles.css` 的代表性快照，不是自动同步的副本，修改样式规则后需人工核对。

## 安装

1. N.E.K.O 窗口 → 宠物 **设置** → **主题包** → 导入 `assets/themes/liquid-glass-lens.zip`。
2. 选中 **Liquid Glass · Lens (液态玻璃)** → **应用**，按需勾选高级玻璃效果。

命令行等价（仓库根目录）：

```python
from pathlib import Path
from utils.config_manager import get_runtime_config_path
from services.theme_packages import ThemePackageStore

data = Path("assets/themes/liquid-glass-lens.zip").read_bytes()
import hashlib; digest = hashlib.sha256(data).hexdigest()
store = ThemePackageStore(Path(get_runtime_config_path("theme-packages")))
store.install(data, digest)
store.set_active_package(digest, effects_enabled=True)
```

## 校验

- `services.theme_packages.parse_package()` 解析通过：21 个资源文件、浅/深各 95 变量、0 个被忽略字段。
- `tests/unit/test_theme_packages.py`（77 用例）与 `tests/frontend/test_theme_packages.py`（18 用例）共 95 个主题测试。
- 无头 Chromium 计算样式核验：折射 filter、squircle 圆角（`superellipse(2)`）、五层玻璃叠加（焦散/扫掠/环境/镜面/噪点）、13s 扫掠动画、Lens 主题色 `#2875ed` 均按预期生效。

## WebGL 实折射档

Lens 风格的 WebGL2 渲染器位于 [`frontend/react-neko-chat/src/liquid-glass/`](https://github.com/Project-N-E-K-O/N.E.K.O/tree/main/frontend/react-neko-chat/src/liquid-glass)（6 个模块）：

| 模块 | 作用 |
| --- | --- | 
| `renderer.ts` | GlassRenderer：Lens GLSL（SDF 圆角盒、斯涅尔折射 1/1.45、厚度 18+57·refraction、RGB 分离色散、菲涅尔、双向光照、焦散、指针滑光、AA）+ 三通道 ping-pong 合成（场景 → 每片透镜局部重折射 → 屏幕） |
| `scene.ts` | 把主题包变量（`--nts-chat-bg`/`--nts-chat-gradient`/`--nts-chat-bg-image` 及其布局字段）+ Lens 风格彩带画法（4 条贝塞尔彩带 + 发光）画成 2D 场景纹理；深浅模式各取一版调色板，并导出 WebGL 材质参数 |
| `jelly-physics.ts` / `jelly.ts` | 弹性按压动效：气泡与输入框按下时 `uBend`/`uPressure` 联动透镜形变（`--jelly-matrix` 弹性矩阵） |
| `tagging.ts` | 把 `.message-list`（panel）、`.message-bubble`（free）、`.system-chip`（small）、`.composer-input-shell` / `.window-topbar`（dock）自动标成 `data-glass` 几何 |
| `useLiquidGlass.ts` | React 钩子：仅在完整聊天窗口挂 canvas（z-index -1，DOM 之上照常交互）；监听主题切换 / 深浅模式 / `/api/theme-packages/changes` 的 `webgl` SSE 事件，并以 `neko:liquid-glass` 广播/localStorage 作为本地即时通道；卸载即完全清理 |

**行为设计**：渲染器就绪时给 `.chat-window` 打 `data-liquid-glass="webgl"`，CSS 侧在该属性下收敛自家玻璃层（`chat-body::before`、面板/气泡底色、backdrop-filter），让 WebGL 画面透出。WebGL2 不可用、上下文反复丢失（≥3 次/60s 判定硬失败）或用户关闭开关时，主题包的 CSS 玻璃层接管。

**开关**：设置 → 主题包 → 「液态玻璃（WebGL 实折射）」；状态由后端主题包存储持久化，设置页与聊天钩子通过 `GET/PUT /api/theme-packages/webgl` 和 `/api/theme-packages/changes` 的 `webgl` SSE 事件同步。`localStorage.neko.liquidGlass.webgl` 与 `BroadcastChannel('neko:liquid-glass')` 是本地预选/即时通道，不是跨窗口的唯一事实源。未配置时默认开启，切换与「应用」按钮无关。

**参数联动与边界**：`scene.ts` 只读取 WebGL 实际支持的字段，`useLiquidGlass.ts` 通过 `glassMaterialFromTheme()` 把结果传给渲染器：

| 主题字段 | CSS 变量 | WebGL 用途 |
| --- | --- | --- |
| `glass.lens` | `--nts-glass-lens` | `refraction`（镜深/折射强度） |
| `glass.dispersion` | `--nts-glass-dispersion` | `dispersion` |
| `--nts-glass-fog` | 自定义渲染宿主变量 | Lens 材质雾化 `fog`；v2 主题包不发射，缺省为 `0.24`。`glass.filter` / `chat.blur` 的 CSS 模糊不参与此映射 |
| `glass.thickness` | `--nts-glass-thickness` | 仅 CSS 回退档使用，不参与 WebGL 折射公式 |
| `glass.panel_tint` → `glass.bubble_tint` → `chat.tint` | `--nts-panel-glass-tint` / `--nts-bubble-glass-tint` / `--nts-glass-tint` | 归一化 `tint` |
| `glass.rim` | `--nts-glass-rim` | 仅作为 emission 的回退色，不再生成独立的 WebGL rim 材质 |
| `glass.highlight` | `--nts-glass-highlight` | `highlight` |
| `chat.glow_color` | `--nts-panel-glow-color` | `emission`；缺省时使用 rim，再缺省使用渲染器默认绿色 |
| `chat.background` / `chat.gradient` / `chat.image` | `--nts-chat-bg` / `--nts-chat-gradient` / `--nts-chat-bg-image` | 2D 场景底色、渐变与背景图 |
| `chat.image_fit/position/repeat/brightness` | `--nts-chat-bg-fit/position/repeat/image-brightness` | 场景背景图的布局与黑色遮罩强度 |

透明材质色按“无覆盖”处理并使用回退色。CSS 专有效果（filter 的 saturate/brightness/contrast、panel/bubble 独立模糊、扫掠、焦散、噪点、ambient/specular 强度与 glow pulse）不会逐项映射到 WebGL；它们仍由 CSS 档负责。因此 CSS 档与 WebGL 档共享部分主题参数，但不是同一份完整参数源，也不保证像素一致。

## 校验（WebGL 档）

- `frontend/react-neko-chat`：`tsc -b --noEmit` 零错误；`vitest run src/liquid-glass` 6 文件 97 用例（弹性物理、标记/un 标记、渐变与颜色解析、材质/图片布局映射、开关读取、动态、脏矩形与 Lens shader 公式）。
- 无头 Chromium（挂载宿主页）实测：7 个 `data-glass` 几何（panel/dock/free 分级正确）、按压弹性注册、`--jelly-matrix` 写入、深浅模式切换、SSE/广播开关切换（关闭→CSS 玻璃恢复 blur(18px)；重开→重挂载）、localStorage 预选关闭→不挂载；GL 侧程序/顶点缓冲/纹理内容/绘制调用均用 `getParameter`/`readPixels` 逐项核实，`gl.getError()==0`。
- 像素级对比：本机 Chromium/SwiftShader 连最小三角形都无法栅格化，故改用 Mesa llvmpipe EGL 独立渲染同一场景纹理与面板几何。修复前 N.E.K.O 与 Lens 在 6 个采样点的 CIE76 最大差为 7.70；恢复 Lens 原始 bevel/thickness 公式并移除自适应 tint 与额外 rim 后，6 点差值全部为 `0.0`，像素逐一一致。该对比是离屏 shader 级验证，不替代有 GPU 的浏览器整窗截图。
