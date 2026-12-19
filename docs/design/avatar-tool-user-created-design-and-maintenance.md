# Avatar 自定义道具设计与维护规范

本文是本地自定义 Avatar 道具的长期设计与维护入口。当前同时存在两种受支持记录：旧 `recordVersion: 2` 继续运行固定切图；`recordVersion: 3` 保存通用图片交互图，并已接入 Web／NEKO-PC 的装备、图片运行与反馈代码。编辑预设、修改／删除一致性和相关自动化已经接入；原生 Electron 已完成 Compact 管理／编辑入口和三项预设的局部检查，预设应用后编辑／重新应用、四端运行画面、跨 surface 生命周期及真实模型反馈仍按实施文档完成人工留证，不能仅凭局部实机检查、代码和自动化视为全部通过。

本文只描述当前已经实现并需要长期保持的产品语义、代码边界和维护规则，不记录实施阶段、临时调试过程或未来设想。若本文与当前代码、测试或可复现运行结果冲突，以可复现证据和当前代码为准，并同步修正文档。

通用道具输入、definition、desktopContract 和运行时规则由以下文档继续统一维护，本文不复制另一套规则：

- `docs/design/avatar-tool-interaction-design-and-maintenance.md`
- `docs/design/avatar-tool-prompt-guidelines.md`

## 当前产品边界

### 已支持

- 用户从 Compact 或 Full 的现有“管理道具”进入同一套创建、修改和删除流程；桌面端使用独立编辑窗口，Web 使用当前页面内足够大的编辑工作区。
- v3 道具由最多 `17` 张同级图片、唯一初始图片和最多 `16` 项完整图片交互组成；图片可自定义名称和可选互动描述。
- 图片交互支持“鼠标点击”和“延时切换”。鼠标点击分别配置按下和松开时的图片动作；延时切换配置等待时间和到时的图片动作；每个动作都可选择某张图片或“图片不变”。
- 编辑器提供“按下切换”“依次切换”和“轮播切换”三个快捷预设。预设菜单以只读教程卡分别引用内置猫爪、棒棒糖和猜拳的真实 definition 图片，说明对应流程和“后续设置”；这些参考内容不进入草稿。教程中的节点和字段必须逐字使用应用预设后界面里的实际名称：“按下切换”对应“鼠标点击 1”的“按下时”与“松开时”；“依次切换”对应“鼠标点击 1”“鼠标点击 2”“鼠标点击 3”的“松开时”；“轮播切换”对应“延时切换 1”“延时切换 2”“延时切换 3”的“切换为”、对应“鼠标点击 1”的“松开时”，并用前三项“延时切换”的“等待”控制轮播速度、用“延时切换 4”的“等待”控制停留时间。猜拳卡只解释“轮播 → 点击停留 → 延时继续”的节奏，并明确不包含胜负判断或结果动画。预设本身只拼互动流程，不读取、不要求、也不自动代入当前图片：“按下切换”生成一个带入口和自连接的完整点击；“依次切换”生成三项点击顺序链，第一项连接第二项、第二项连接第三项，第三项没有后续连接；“轮播切换”生成三个等周期延时节点的循环、一个完整点击节点和一个独立点击后延时节点。初始图片只连接第一段轮播延时，每个轮播等待位置都同时等待下一段延时或该点击；原来的点击回连被严格拆成“点击 → 点击后延时 → 第一段轮播延时”，新增延时只有一个出口，不连接点击，也不改变其它轮播连接。其默认构图把三段轮播横向排列，点击与点击后延时纵向排列，循环回线和点击后回线使用分离走廊；这只是预设草稿的位置与端口选择，不是预设专用路由。全部图片动作先使用现有“图片不变”，延时使用同一个普通延时默认值，由用户自行选择图片和等待时间；不增加新的草稿动作、运行事件或内部数据结构。用户随后仍可按普通 v3 图自由修改。每次应用都生成一份新的普通 v3 图；预设身份不进入 record、definition 或 runtime，也不会被本次修改反向改变。
- 初始图片与完整交互、完整交互之间使用有方向的连接；连接保存用户实际选择的起始边和结束边，允许合法循环、自连接、回连和可区分分支。
- 整个互动编辑器的节点在拖动过程中保持自由，仅在松手时按轻量网格一次性校正落点；键盘细步移动不强制吸附。折线和曲线共用同一节点位置与端口；相对两侧仍有共同可用区间且共享直线不穿节点、不与已有连接冲突时，无论节点远近，路由器都优先沿节点边缘调整两端落点形成单段直线，否则才沿用通用避障与多线分流规则。
- 可选普通互动 MP3。
- 可选概率彩蛋：概率、彩蛋图片、彩蛋互动描述和可选彩蛋 MP3。
- v3 创建成功后进入现有道具库，不自动装备；可以再次打开、完整恢复并修改。
- 有效 v2/v3 均从同一道具库装备；v3 由初始图片进入完整交互图，在 Web/PC 使用同一按下前图片反馈语义。
- 修改继续使用原本地 ID；v2 只有在用户打开并明确保存时才转换为 v3。
- 删除入口只位于修改页，删除后清理该道具的记录、资源、当前使用态和当前 surface 槽位。
- Full 与 Compact 加载同一权威本地目录，并分别保存自己的三槽选择。
- v2/v3 分别由 Web 与 Electron Pet 使用对应 definition/profile 运行；Host/Python 根据 revision 和权威记录选择对应描述。
- 本地目录随应用存储根迁移，但不进入云存档。

### 明确不支持

- 自动保存、可恢复草稿、音效试听或音量设置。
- 复制、版本历史、导入包、导出包、分享、市场、云同步或跨设备同步。
- Full／Compact 活动槽位同步。
- 用户配置命中范围、连续阈值、动作、效果类型、anchor、hotspot、窗口行为、协议字段或任意脚本。
- HTML、SVG、APNG、动画代码、网络图片 URL 或任意文件路径。
- 为自定义道具重建 Manager、三槽、pointer runtime、播放器、效果调度、模型回复或 memory 系统。
- 修改四个内置道具的 definition v1、资源或行为。

新增能力必须延续现有窄链；不能因为未来可能增加模式而预建通用脚本系统、可配置状态机或第二套运行时。

## 用户流程与页面职责

### 创建

1. 用户在 Compact 或 Full 打开“管理道具”。
2. 道具库最后显示一个创建加号。
3. 点击加号后进入独立编辑工作区；桌面复用单个命名窗口。同一目标只聚焦、不重新载入；切换到另一新建／修改目标前若已有未保存编辑，先确认放弃，取消则保留原窗口和草稿。确认后才切换并聚焦；关闭窗口仍按下述规则丢弃本次内存改动，不创建可恢复草稿。
4. 用户填写名称，添加同级图片、选择唯一初始图片并按需填写图片名称和互动描述。
5. 用户添加完整图片交互、配置图片动作和延时，并在画布上连接流程。
6. 用户可以选择普通互动 MP3，也可以开启并填写完整彩蛋配置。
7. 保存时检查内容、引用、可达性和同一等待位置的触发歧义。保存失败保留全部编辑内容，并把可定位错误带回对应字段或交互。
8. 保存成功后刷新同一管理目录并返回；新 v3 道具不自动装备，用户可从道具库自行装备。

创建页字段顺序保持为：

```text
左侧：互动流程画布、完整交互和连接
右侧 / 道具设置：名称、同级图片、初始图片、图片描述、普通音效和彩蛋
右侧 / 互动设置：当前完整交互或连接
底部：删除（仅修改页）/ 取消 / 保存
```

底部操作固定在页面下方。只有中间表单内容确实超过可用高度时才内部滚动；默认单项布局不应出现无意义滚动条。

### 修改与删除

- 自定义道具卡片只有一个修改入口；有效 v2/v3 卡片主体负责装备。
- 修改入口必须阻止卡片装备和拖拽事件。
- 修改页复用创建表单，不复制第二套字段、校验或布局。
- 修改页完整带入当前名称、图片、初始图片、图片名称与描述、交互名称、节点位置、连接及选边、普通音效和彩蛋。
- 未重新选择图片或音效表示保留；可选音效只能通过显式移除操作删除。
- 返回或关闭时丢弃本次内存改动，不修改权威记录；保存失败同样不修改权威记录，但必须保留当前页面内的全部编辑内容供用户修正或重试。
- 保存修改继续使用原 `local-<uuid-v4>`，槽位和顺序保持不变。
- 打开 v2 时使用与编辑器预设相同的生成器在内存中构造可编辑 v3 图；取消不写盘，明确保存才以原 ID 写成完整 v3。转换结果不保留 `changeMode` 或预设身份。
- 删除按钮只位于修改页底部，并经过二次确认；创建页、管理页卡片、内置道具和 Full 均不显示删除入口。

### Full／Compact

- 两个 surface 都读取同一个后端本地目录。管理目录保留 v2/v3 全部有效条目；运行 registry 从当前有效的 v2/v3 运行投影构建。
- 两个 surface 分别保存最多三个活动槽位。桌面 Full 使用 `persist:neko-full-chat` partition，Compact 使用默认 partition；相同 storage key 不代表共享选择。
- 创建、修改或删除不会主动覆盖另一 surface 的槽位；发起删除的 surface 只精确清理自己的内存槽位、持久化槽位和当前使用态。
- 隐藏或另一 surface 在重新获得 lease 或刷新权威目录时，按当前 ID 和资源版本保留或刷新自己的状态。若已保存的本地 ID 不在权威列表中，必须再以 detail 请求得到精确 `tool_not_found` 才清理自己的槽位；坏记录隔离、详情畸形或临时请求失败都保留槽位意图。

## 表单语义与校验

### 图片与完整交互

- 所有道具图片地位相同，只通过 `initialImageId` 选择唯一初始图片；图片资源按记录顺序规范化为 `image-000.png`、`image-001.png` 等文件名。
- 图片和完整交互都有稳定 ID。图片 ID 使用 `img-*`，完整交互 ID 使用 `ix-*`；编辑会话生成的连接 ID 不落盘。
- “鼠标点击”是一个完整交互，不把按下和松开拆成节点；“延时切换”也是一个完整交互。
- 初始图片只表达进入一次运行周期时显示的图片和流程入口，不额外制造“初始操作”。
- 连接两端保存 `sourceSide` 和 `targetSide`。画布路径、概览状态、选中项和临时连接 ID 不属于业务记录。
- 保存要求至少一项完整交互、初始图片至少连接一项互动、所有互动均可从初始图片到达，且同一等待位置不能出现两个无法区分的鼠标点击或相同延时。

### 文本

- 名称必填。NFC 归一化、去除首尾空白并合并连续半角空格后长度为 `1–20` 个字符。
- 名称只允许 Unicode 文字、数字、半角空格、`-` 和 `_`；不允许换行、emoji、控制字符或其它符号。
- 道具名称只用于显示，不参与本地 ID。编辑器保存前用当前已加载的道具目录判重：创建时不能与已有内置或自定义道具重名，修改时排除当前道具自身；比较前执行 NFC、首尾空白、连续空格和大小写归一。
- 图片名和完整交互名允许留空；留空时按当前类型和顺序显示默认序号名。图片名称在同一道具内不得重复，交互名称也不得重复，两组名称分开判断。
- 每张图片的互动描述可选，去除首尾空白后最长 `100` 个字符；空描述表示将来运行时只执行本地图片交互，不调用模型。
- 彩蛋开启时，彩蛋互动描述必填并使用相同长度与控制字符规则。
- 互动描述允许正常标点和换行；它不是可执行脚本。正常点击后选中的用户原文就是本次新增给角色的即时提示词，不能被道具名称、图片外观或固定模板改写。
- 前端使用当前已加载目录完成跨道具显示名称判重和即时提示；该规则不提升为后端存储不变量，因此并发编辑或绕过界面的请求不获得全局名称唯一保证。其它内容、引用、资源和容量限制始终由后端执行最终权威校验。

### 图片与音频

- 图片只接受真实、可完整解码、非动画且不是完全透明的 PNG。
- 后端使用 Pillow 校验格式、帧数、像素上限和完整解码，并重新编码为静态 RGBA PNG；原始上传和规范化输出都必须满足单图字节上限。
- 音频只接受真实可解码、包含音频流且不超过时长和大小上限的 MP3；使用 PyAV 校验。
- 自定义道具的 multipart mutation 必须在 FastAPI 解析表单前完成 loopback、CSRF/origin 与请求聚合体积守门；缺失或低报 Content-Length 的流式超限也必须由外层守门返回统一 413 并关闭未读连接，不能被 FastAPI 内层异常响应替换；endpoint 仍按文件读取并复验单文件上限、格式和内容，不能只依赖全局非 multipart body cap。
- 单图大小、像素、音频大小和时长、图片数、互动数、连接数、最大延时、有效可见道具数量和本地总占用由后端 `AVATAR_TOOL_LIMITS` 唯一定义；v3 当前上限为 `maxImages: 17`、`maxInteractions: 16`、`maxLinks: 32`、`maxDelayMs: 600000`。被证伪的记录既不占有效道具数量也不占总占用，但只是暂时读不出来的必须照常占名额（判据见「权威存储与 API」）。前端读取 limits 展示和校验，后端仍是权威来源。
- 用户原文件名不进入记录或资源路径。

### 彩蛋

- 彩蛋是一个完整可选块，关闭时不保存概率、图片、描述或音效，也不执行 RNG。
- 概率由 `1%–100%`、步进 `1%` 的滑杆选择，默认 `10%`；记录中保存为 `0 < probability <= 1` 的小数。
- 彩蛋命中时使用现有 `random-scatter` 效果。
- 声音选择顺序固定为：彩蛋音效 → 普通音效 → 静默。
- 每次有效互动最多播放一次选定声音。

## 权威存储与 API

### 本地目录

自定义道具保存在 `ConfigManager.app_docs_dir` 下，不写入仓库、浏览器 localStorage 或 Electron partition：

```text
app_docs_dir/
  avatar_tools/
    local-<uuid-v4>/
      record.json
      image-000.png     # v3；v2 继续使用 default.png / change-*.png
      image-001.png
      normal.mp3       # 可选
      special.png      # 彩蛋存在时
      special.mp3      # 可选
```

必须保持以下不变量：

- ID 由共用创建页在一次创建会话开始时生成，严格为 `local-<lowercase-uuid-v4>`；不向用户显示或开放输入。同一会话的保存重试复用该 ID，删除后的新建会话重新生成；不为已删除 ID 增加永久 tombstone。
- 每个道具独占一个目录，所有资源只属于该道具。
- 记录只引用应用生成的同目录相对文件名，不接受绝对路径、`..`、软链接或其它道具的资源。
- 资源顺序来自 record 的有序列表，不依赖目录枚举或用户文件名。
- 目录实际文件必须与 record 引用形成严格闭包；缺失、重复声明之外的多余文件或私有记录暴露均应拒绝。
- record 保存每个受管理资源的 SHA-256。逐字节核验发生在真正消费资源的地方——详情／修改、互动落库前的权威读取——这些入口只接纳与摘要一致的资源。公开目录列表本身只做轻量校验（记录形状、资源存在、摘要键集合、资源闭包），因为前端每次窗口聚焦都会拉取它，逐字节重算会让列表开销随总字节数增长。轻量校验不得被当成核验的替代：任何入口都不能以大小、时间戳或其它文件元数据判定资源完好。
- **隔离的判据是「记录已被证伪」，不是「摘要对不上」**。摘要不符、资源大小越界、闭包不符、JSON 非法、schema 不符都属于被证伪，一律隔离；后几种在轻量校验里就能发现，所以列表本身也会隔离它们。**读失败（文件被占用、网络盘抖动）不等于损坏，绝不隔离** —— 否则一次杀软扫描就能永久藏掉一个好道具。「道具不存在」同样不属于被证伪。
- 被隔离的道具既不进公开目录，也不占有效道具数量和总存储配额：它在界面上看不到，编辑页也打不开，用户没有任何入口能删掉它，继续计入等于把名额和剩余空间永久扣走。相对地，**只是这一轮读不出来的道具必须照常占名额** —— 缺席不等于不存在。
- 隔离是进程内状态，重启后重新评估；成功的创建／修改／删除解除对应道具的隔离。
- 各类读取都必须有界，且不能为此牺牲正常路径的开销：`record.json` 按 schema 上限一次读定量即判定；资源按其类型上限在已打开的 fd 上先 `fstat` 预检（用实际大小读，不要为一张小图预分配整个上限的缓冲区），摘要计算还要按累计字节封顶，因为 `fstat` 只是快照、外部写者仍可能在之后追加，而这段循环全程持有 store 锁。
- `record.json` 永远不进入 HTTP 资源空间。

### record v2

```text
recordVersion: 2
id: local-<uuid-v4>
name: 用户显示名称
defaultImage: default.png
imageChange:
  mode: press-swap | click-advance
  items:
    - image: change-000.png
      meaning: 该图片对应的互动描述
interaction:
  normalSound: normal.mp3                 # 可选
  special:                                # 整块可选
    probability: 0 < number <= 1
    image: special.png
    meaning: 彩蛋互动描述
    sound: special.mp3                    # 可选
resourceDigests:
  default.png: <sha256>
  change-000.png: <sha256>
  normal.mp3: <sha256>                    # 仅资源存在时
  special.png: <sha256>                   # 仅资源存在时
  special.mp3: <sha256>                   # 仅资源存在时
```

### record v3

```text
recordVersion: 3
id: local-<uuid-v4>
name: 用户显示名称
images:
  - id: img-<stable-id>
    name: 可选自定义名称
    resource: image-000.png
    meaning: 可选互动描述
initialImageId: img-<stable-id>
imageInteractions:
  initialImagePosition: { x, y }
  initialLinks:
    - to: ix-<stable-id>
      sourceSide: top | right | bottom | left
      targetSide: top | right | bottom | left
  items:
    - id: ix-<stable-id>
      name: 可选自定义名称
      trigger: { kind: mouse-click } | { kind: after, delayMs }
      actions:
        # mouse-click: press + release；after: complete
        <timing>: { kind: keep } | { kind: show, imageId }
      editorPosition: { x, y }
  links:
    - from: ix-<stable-id>
      to: ix-<stable-id>
      sourceSide: top | right | bottom | left
      targetSide: top | right | bottom | left
interaction:
  normalSound: normal.mp3                 # 可选
  special:                                # 整块可选，结构与 v2 相同
resourceDigests:
  image-000.png: <sha256>
  normal.mp3: <sha256>                    # 仅资源存在时
  special.png: <sha256>                   # 仅资源存在时
  special.mp3: <sha256>                   # 仅资源存在时
```

v2 和 v3 都使用精确键集合、资源白名单与目录闭包。未知 `recordVersion`、未知触发或动作、字段缺失、多余字段、非法 ID／引用／选边／坐标、不完整可选块、不可达互动或有歧义的同级触发直接拒绝；已经落盘且被证伪的记录进入现有隔离流程，不做猜测性 fallback。v2 不在读取时自动迁移；只有用户明确编辑并保存，才由当前编辑模型写成完整 v3。

### API 与 DTO 边界

- `GET /api/avatar-tools`：返回全部有效 v2/v3 记录的管理与运行所需最小公开投影和 limits；单条坏记录只记录日志并跳过。v3 运行投影直接由同一权威 record 派生，不另建可分叉的目录或详情请求链。
- `GET /api/avatar-tools/{tool_id}`：为共用修改页返回该 ID 的完整可编辑详情、受管理资源标识和 limits。
- `POST /api/avatar-tools`：创建一个新道具。v3 multipart 只允许 `record_version=3`、`manifest` 和重复 `uploads`；manifest 中的每个上传索引必须恰好引用一次。
- `PUT /api/avatar-tools/{tool_id}`：以详情 revision 为基线完整更新，保持同一 ID。
- `DELETE /api/avatar-tools/{tool_id}`：删除合法本地 ID 的独占目录。可选查询参数 `?base_revision=<详情 revision>`：带上时（即使为空）只删除仍停在该 revision 的记录，不符或格式非法按 409 `tool_revision_conflict` 拒绝（响应形状与修改冲突相同），旧修改页不能删掉另一窗口刚保存的新版本；重复携带按 400 `request_fields_invalid` 拒绝；不带时保持原有行为。记录已被证伪（非暂时性 `record_invalid`）时没有更新的有效版本需要保护，照常允许删除，坏道具不能因此变得删不掉；记录暂时读不出来则按 503 拒绝，什么也不删。revision 读取落在删除的初次身份观察与移动前重验之间，读取期间的改写同样被重验拦住。
- `/user_avatar_tools/...`：由 `AvatarToolStaticFiles` 只读暴露 allowlist 内的 PNG／MP3；摘要匹配后必须从同一次打开并核验的文件实例返回字节，不能重新按可替换路径打开，同时保留 HEAD、条件请求和音频 byte range 语义；Range 数量必须在解析和 multipart 物化前受固定上限约束。
  - 请求必须恰好携带一个合法摘要形态的 `v`。缺少 `v`、摘要畸形、大小写不符或附带额外参数一律拒绝，不得回退到未经核验、也不受管理大小上限约束的通道 —— 资源 URL 只有一个生产者（`_asset_url`），任何其它形态都不是本应用发出的请求，放行等于把手工改动或同步损坏的存储根里的任意字节直接流出去。
  - 这一层只负责按 allowlist 提供字节或拒绝，不做完整性裁定：它读到的字节与任何 record 都来自两次独立打开，中间可能夹着一次原子发布，据此判定会误伤刚更新好的道具。完整性归 store 的消费点。
  - 公开路径判定涉及 symlink／resolve／stat 等同步文件系统调用，必须放在事件循环之外执行。
  - 存储根**自身**是软链接不构成拒绝理由：用软链接把存储挪到别的盘是正当操作，而写入侧从不拒绝这种根，服务侧单方面拒绝只会让道具建得出来、图却全是 404。穿越由 `resolve()` 归一后与根比较挡住；根**里面**的道具目录和资源文件仍然必须是实体，那才是能指到根外面去的一类。

公开列表 DTO 必须带实际 `recordVersion`、`id`、内容 `revision` 和 `name`。v2 继续返回 `changeMode`、`defaultUrl`、有序 `changeUrls` 及可选音效/彩蛋运行投影；v3 返回管理卡片的 `initialImageUrl`，以及运行所需的有序稳定图片 ID 与 URL、每张图片的 `hasMeaning`、初始图片、完整交互的触发与图片动作、初始/后继连接、可选普通音效及彩蛋概率、图片和音效 URL、彩蛋 `hasMeaning`。画布位置、连接选边、交互名称和描述正文不进入运行投影。所有资源 URL 必须是单 `/` 开头、无反斜杠和 fragment 的同源绝对路径，并且必须且只能携带一个非空 `v` 参数；`v` 的内容身份规则见下方原子性约束。互动描述正文不得进入公开列表、registry、desktopContract 或 PC；只有修改详情和 Python 权威 record resolver 可以读取。

v3 `POST`／`PUT` 共用一份 JSON manifest 与 `uploads` 字段；`PUT` 另外必须带 `base_revision`。保留媒体只允许引用该道具当前 record 的受管理资源，v2/v3 字段不得混用。Router 仍在读取文件前完成权限和聚合上限检查，并在成功或失败路径关闭所有上传对象。

POST、PUT 和 DELETE 必须经过 loopback access、同源 mutation 校验和存储写围栏。PC 只消费同源资源 URL，不读取磁盘路径或 record。

### 原子性与恢复

- 创建在同父目录的 `.local-<uuid>.uploading` 中组成完整记录，校验通过后一次原子改名为正式目录。
- 同一创建会话的保存和重试必须复用同一个 `tool_id`；正式目录已存在且规范化 record 与资源逐项一致时，按同一次创建的幂等重放返回原公开记录。相同 ID 携带不同内容时必须明确冲突并保留表单，不能把旧记录误报为本次保存成功，也不能用重试内容覆盖原记录。
- 修改在 `.local-<uuid>.updating` 中组成完整新目录；保留资源也复制为受管理副本，全部校验通过后通过 `.backup` 完成正式目录替换。
- 修改 revision 必须来自该道具完整 record 与资源的内容身份，不能只依赖文件大小或修改时间；仅替换资源也必须产生新 revision，并使旧修改页得到冲突。
- 公开资源 URL 的不可变版本参数直接使用对应资源摘要，不能使用大小或修改时间；record、revision 和资源 URL 必须指向同一份内容身份。
- 任一步失败必须保留原正式记录，并清理本次可证明属于该操作的临时目录。
- 删除在改名前独占创建并持久化 `.local-<uuid>.deleting.unverified` 授权文件，记录初次观察的目录身份（忽略改名本身改变的目录 ctime）和 `record.json` 身份。正式目录改名为 `.local-<uuid>.deleting` 后，必须确认实际移动对象与授权相符，才能移除授权文件并清理目录；改名前的重验不能代替移动后的确认。
- 删除在移动后发现实际移动对象与授权不符（或授权文件读不出来）时，移走的东西没有被授权删除：先确认正式路径确实不存在（POSIX rename 会静默顶掉空目录，正式路径被占着时绝不覆盖），把 `.deleting` 挪回正式路径并持久化，再移除授权文件，按 409 报删除失败，等于这次删除从未发生。顺序不能反：先撤授权再挪回，崩溃会留下一个没有授权文件、会被当成已确认删除清理掉的 `.deleting`。挪回本身做不到时保留现场交给启动恢复。
- 启动恢复遇到带授权文件的 `.deleting` 时，只有身份相符才继续清理。身份不符或授权文件无效时，这次删除无法被证实，**撤销它而不是无限期保留**：授权绑定了 `st_dev`/`st_ino`，存储根被复制或迁移后永远对不上，保留副本只会让它一直拦住这个 ID、在界面看不见的地方占着配额。正式路径确实不存在时，按删除路径同一套顺序把 `.deleting` 挪回正式路径、持久化、再移除授权文件（绝不覆盖已存在的正式路径）；道具重新出现，用户需要的话可以再删一次。挪回暂时做不到时保留副本和授权并保持待恢复，下次重试。正式路径被占着时保留副本，副本继续计入总配额；这样保留的副本只关系到它自己的 ID：它存在期间，同 ID 的创建和修改以 409 `tool_delete_pending` 拒绝，其它 ID 的写入照常进行，不能让一份身份永远对不上的副本把整个存储根卡在待恢复、让所有写入一直 503。用户在界面上只看得到正式目录那一份，所以**用户明确删除这个 ID** 时，在修订号校验、写入围栏和正式目录身份重验都通过之后，先把副本改名停放到 `.<id>.retained` 并严格持久化、再把授权文件改名到副本旁边的 `.<id>.retained.unverified`（仍在存储根里，同一次严格持久化就能覆盖；不放进副本里，免得副本里恰好同名的条目被当成授权挪走，而跨目录改名还要另外持久化目标目录），每一步都是**先改名认领、再核对认领到的东西**（递归到每个条目，忽略改名本身改变的 ctime；目录的 mtime 也忽略，内容变化由递归条目反映）：先核对再改名会留下一个窗口，同步客户端恰好在这时换进来的新版本会被停放后删掉。核对不上就原样改名挪回、按 409 拒绝。随后严格持久化存储根（Windows 或文件系统本身不支持目录同步，即返回 `EINVAL`／`EBADF`／`ENOTSUP` 时按尽力处理，否则这类存储上的 ID 会永远删不掉），然后照常暂存并删除正式目录，最后才删掉停放的副本和它旁边的授权。持久化或正式目录暂存失败时，按相反顺序把授权和副本改名挪回原位；原授权一律改名放回原位，覆盖这次删除写下的授权或期间出现在那里的任何文件：原授权已知对不上副本，外来的那份却可能恰好能授权它；原授权放不回去时，只有确认原位的授权对不上副本才把副本挪回，否则副本留在停放名下。挪回原位的授权要确认对不上副本（停放期间它可能被改写；恰好能授权副本时换成一份对不上的授权），授权回到原位这一步要先严格落盘，再把副本挪回 `.deleting`，落不了盘就让副本留在停放名下，由恢复连同授权一起挪回，避免崩溃后留下一个无授权、会被清掉的 `.deleting`。`.deleting` 已被别的东西占着时，原位授权属于它，不去动。回滚以改名为主，磁盘满时通常也能回到「保留副本」状态；只有原授权改名放不回去、原位又空着，或者原位的授权恰好能授权副本时，才补写一份对不上的授权。补写或改名失败时，副本留在停放名下并登记待恢复。恢复在处理完 `.deleting` 和孤立授权之后再按剩下的状态处理 `.<id>.retained`：正式目录还在、`.deleting` 不在，说明删除没有暂存就中断了，把原授权和副本挪回「保留副本」状态（副本旁边的授权不在时补写一份对不上的授权，副本里的条目一个不动）；正式目录和 `.deleting` 都不在，说明删除已经完成，停放的副本和它旁边的授权随之丢弃；副本已经不在、只剩旁边的授权时，那份授权也清掉（是目录时不递归删除，保留现场）；`.deleting` 还在（证实不了又挪不回的删除）或正式路径被非目录占着时，删除有没有发生判断不了，保留停放的副本，只以 409 `tool_recovery_pending` 拦住这个 ID 的创建、修改和删除；之后周围状态变得可判断时（正式路径空出来或重新是目录，且 `.deleting` 不在、或恢复能清掉或挪回它），下一次操作这个 ID 先重跑一轮恢复，不必等重启；仍判断不了时不重跑，免得每次操作都扫一遍整个存储根。`.<id>.retained` 继续计入总配额。中途崩溃因此不会在删除没发生时丢掉副本；任何一步拒绝这次删除，副本都原样保留。`.deleting` 不是这种可清掉的保留副本时（比如被换成了普通文件，或者授权位置是一个目录：明确删除也不能丢弃目录里的东西），创建、修改和删除都以 409 `tool_recovery_pending` 拒绝，界面不会提示用户去删除。否则这个道具永远改不了也删不掉。探测暂时失败仍判恢复未完成并保持待恢复；`.uploading` 残留同样继续全局拦截写入（上传孤儿不计入配额）。未决的 `.backup` / `.updating` 按原因区分：探测或读取暂时失败属于瞬时问题，继续全局拦截；正式路径被非目录占着属于持久的单 ID 异常（见下文），只以 409 `tool_recovery_pending` 拦住同 ID 的创建、修改和删除，不把存储根留在待恢复，否则所有写入一直 503、每次列表都要重跑一遍带 hash 的恢复。修改发布只在发布同一 ID 时才清掉该 ID 的未决 backup，所以按 ID 拦截已经足以保护它。只有 `.deleting` 确实不存在、也没有同 ID 的 `.<id>.retained` 时才可回收孤立授权文件（回收失败留到下次，不让整轮恢复抛出）；授权位置是目录时，本模块只在那里写文件，目录里是什么无从确认，不递归删除，保留现场并以 409 `tool_recovery_pending` 只拦这一个 ID；有停放副本时，这份授权是副本停放到一半时留下的原授权，交给停放副本的处理随副本一起回到原位。没有授权文件的旧版或已经确认的 `.deleting` 残留仍按原有规则清理。
- 创建、修改和删除由同一进程内 mutation lock 串行化，使数量、总占用和发布属于同一操作。
- 写围栏检查必须发生在创建目录或清理残留之前；启动恢复被围栏阻止时只标记待恢复，不改动候选目录，待后续存储操作重新通过围栏后再完成恢复；存储维护或迁移期间明确拒绝写入。
- 更新成功后若旧 `.backup` 暂时无法清理，其实际占用必须计入后续总存储配额，直到启动恢复或同 ID 后续操作将其清理。
- 启动初始化只处理本模块严格命名的临时目录和可证明完整的备份；清理失败必须保持待恢复状态，不能让残留目录脱离配额与后续恢复；删除在发布删除前必须先清理同 ID 的旧 backup，使已删除道具不能在启动恢复中复活。普通 GET 不执行清理，也不扫描其它目录；唯一例外是启动初始化已因存储暂时不可用、写围栏或任何意外异常（包括写围栏检查本身抛出的异常）而挂起时，首次重新确认目录可用且通过围栏的存储操作必须先完成同一初始化恢复；初始化先把存储根登记为待恢复，只有恢复确实走完才撤销。
- 启动初始化不做全量内容复核。恢复只遍历留下 `.updating` 或 `.backup` 痕迹的 ID；给每次冷启动摊上 O(总字节数) 的摘要重算是不可接受的回归，正常启动必须一个受管理资源都不 hash。
- **能否用 backup 覆盖正式目录，判据是「有没有东西会被牺牲」，不是「正式目录是否有效」**：
  - 正式目录有效 —— 任何情况下都不许被顶掉，`.backup` 只是残留，连同 `.updating` 一起清理；
  - 正式目录**确实不存在** —— 可以回滚，没有内容会被牺牲（修改回滚时会先删 `.updating` 再把 backup 挪回，最后那步失败正是这个状态，不恢复就真丢了）。「不存在」不等于「不是目录」：正式目录的名字被普通文件或软链接占着时，那是**有东西**在那儿，见下一条；
  - 正式目录存在但被证伪 —— 只有 `.updating` 作为真正的暂存**目录**存在时才允许回滚；同名普通文件不构成中断证据。没有中断证据时，`.backup` 只是上一次成功修改的残留，拿它覆盖等于回滚用户的最新版本。
- 正式目录的名字被非本模块创建的东西占着（同步客户端或手工操作留下的普通文件、软链接）时，两个方向都不能走：拿 `.backup` 覆盖要先删掉用户的东西，违反下面「不替用户删除」这一条；直接清掉 `.backup` 又可能丢掉这个道具仅存的副本。保留现场，但这只关系到这一个 ID：不把存储根留在待恢复，改为以 409 `tool_recovery_pending` 拦住同 ID 的创建、修改和删除，其它 ID 照常写入。占位的东西被移走、正式路径确实不存在后，同 ID 的下一次写入会先登记并跑一轮恢复（回滚 backup 或清掉无用残留），再继续。
- 恢复不替用户删除正式目录。被证伪也包括「资源闭包不符」，而那可能只是同步客户端或用户往道具目录里放了别的文件，删掉会连带丢失他的原始内容；登记隔离即可。反过来，**被证伪或不可用于回滚的 `.backup` 必须清理** —— 它进不了公开目录、界面上也没有任何入口能删，却一直计入总占用。
- 恢复中的读失败与「被证伪」必须分开：读不出来（文件被占用、网络盘抖动）保留现场并让该存储根留在待恢复状态，下次再判；只有被证伪才做破坏性处置。判定未完成时不得清除待恢复标记。
- 这条同样适用于**文件系统探测本身**，而且是整个模块的不变量，不只是恢复路径的。`Path.is_dir()` / `Path.is_file()` / `Path.exists()` 会把任何 `OSError` 压成 `False`，于是「这次没读到」被静默改写成「它不在」—— 而「不在」恰好是放行破坏性动作、释放名额、少算配额的那个答案。凡是据此做判断的地方，都必须用能区分「确实不在」与「这次没读到」的探测（`os.lstat` 分辨 `FileNotFoundError` 与其它 `OSError`），并按站点各自决定读不到时算什么。**读不到一律不得当作不存在**：

  | 探测点 | 读不到时必须 | 当成「不存在」的后果 |
  | --- | --- | --- |
  | 恢复时的正式目录 / `.updating` / `.backup` | 保留现场，留在待恢复状态（正式路径确定被非目录占着不是读不到，按单 ID 拦截处理） | 旧 `.backup` 顶掉盘上完好的正式目录，静默回滚用户数据 |
  | 记录读取和校验触及的每一项（`record.json`、道具目录、声明的资源、闭包遍历项） | 一律报暂时性失败（`transient`），不报 `tool_not_found`、`record_invalid` 或「闭包不符」 | 启动恢复把健康道具判成「被证伪」，隔离它甚至拿旧 backup 顶掉它 |
  | 暂存目录大小（`_directory_bytes`） | 拒绝写入 | 低估暂存字节，放行一次本该被拒绝的更新 |
  | 恢复时的 `.uploading` / `.deleting` 残留及 `.deleting` 对应的正式路径 | 判定未完成，保持待恢复 | 待恢复标记被清掉，孤儿本进程内不再重试，继续绕过或占用配额 |
  | 名额计数的道具目录 | 保守计入，照占名额 | 少算一个名额，上限被悄悄突破 |
  | 配额统计的目录和文件 | 拒绝写入（存储暂时不可用） | 总量被低估，`maxTotalBytes` 形同虚设 |

  反过来，纯清理路径（`remove_owned_directory`、删除前的残留清理）读不到就跳过是安全的：那只会少删一次，不会做出破坏性判断，且后续操作会再遇到它。

- **破坏性动作之前必须重新确认授权它的那个前提**。校验一个 `.backup` 要把它的每个资源逐字节 hash 一遍，这段时间足够同步客户端发布一个新的正式目录 —— 拿授权时的旧观察去删它，抹掉的是用户刚同步下来的新版本。删除/替换之前重新探测，状态和授权时不一致就整轮弃权。这一条对所有「先观察、后破坏」的两段式操作成立，不只是恢复路径。

`avatar_tools` 必须加入应用存储根迁移、storage diagnostics 和“运行时是否有用户内容”的识别，但不能因此进入云存档托管列表。

“有没有用户内容”的扫描一般把点开头的子项当作噪声跳过（`.DS_Store` 之类），但本模块的原子更新恰恰用点开头的目录做暂存。更新被打断时，`.local-<uuid>.backup` / `.local-<uuid>.updating` 可能是某个道具**仅存的副本**，而 cloudsave bootstrap 的 legacy 导入跑在道具恢复之前：一旦目标根被判定为“没有用户内容”，导入会不备份就整根替换，把这两个可恢复目录直接删掉。因此这类事务暂存目录在该判定中必须算作用户内容 —— 但判据只放宽到本模块自有的事务命名，普通点文件仍然是噪声。

删除的 `.local-<uuid>.deleting.unverified` 授权文件也属于用户内容识别范围：它存在时，旁边的 `.deleting` 可能保存着未经授权删除的并发新版本。该标记必须阻止 bootstrap 把存储根当成空根；不带此标记的普通删除残留继续按已授权删除处理。

## 动态 definition 与运行时

### ID、label 与 registry

- `BuiltInAvatarToolId` 保持四个内置 ID 的封闭集合。
- `LocalAvatarToolId` 严格匹配本地 UUID 格式。
- `AvatarToolId` 是两者的联合；本地 ID 不加入内置静态 tuple。
- 内置道具使用 i18n label，本地道具使用 literal label；用户名称不能伪装成 i18n key。
- 管理目录保留全部有效 v2/v3 条目；每个 surface 的运行 registry 用“内置 registration + 当前有效的 v2/v3 definition”生成不可变 snapshot。无效运行投影不能作为可装备定义，也不能让旧 revision 的 session 继续使用新记录。
- 资源查询必须以 `(toolId, resourceId)` 为作用域，多个本地道具可以复用内部 sound/effect ID 而不串用资源。

本地列表首次权威加载完成前，不能把保存槽位中的 `local-*` 当作未知 ID 清除。首次加载失败保留已保存槽位；已有 snapshot 刷新失败继续使用上一份 snapshot。创建、修改和删除后的请求代次必须使旧 GET 失效，迟到响应不能覆盖较新的权威结果。当前选择的本地 ID 若在新的权威 registry 中消失，当前 surface 必须立即安全停用该道具，不能在过渡渲染中继续读取已经不存在的 registration；持久化槽位只有在 detail 精确确认 `tool_not_found` 后才清除，列表缺项本身不等于删除。

### definition v2

四个内置道具继续使用 definition v1。record v2 自定义道具构建 definition v2；record v3 构建 definition v3 / `custom-graph`，不得降级投影成 definition v2。以下固定切图规则仅属于 v2：

- 帧 `0` 是默认图片；帧 `1..N` 对应 record 变化项 `0..N-1`。
- `press-swap` 恰好一个变化帧；`click-advance` 至少一个变化帧。
- `actionId` 固定为 `interact`。
- intensity 只允许 `normal` 和 `rapid`。
- touch zone 复用 `ear / head / face / body`。
- 普通 sound、chance、chance sound 和 effect 仅在记录实际配置时声明；不使用空对象、空字符串或伪造资源占位。
- chance field 固定为 `specialTriggered`；chance 不存在时不调用 RNG，也不输出该字段。
- 显示尺寸、anchor、hotspot、音量、连续判定和 `random-scatter` recipe 由代码常量提供，用户不能修改。

固定 builder 只把权威公开 DTO 转成 definition。后端不保存或生成前端 definition，PC 也不重建本地 definition。

### 一次互动

所有自定义道具复用现有 press/release pointer session：

1. 范围变化只改变当前帧大小。
2. `press-swap` 只在未锁定且命中 avatar 的 pointer down 临时显示帧 `1`，但不提交；release 或 cancel 后恢复帧 `0`，页面背景按下保持帧 `0`。
3. `click-advance` 只在有效 release commit 时前进一帧并封顶；无效点击不前进。
4. release 必须重新验证 bounds、UI exclusion、同一 pointer/button、移动阈值和 touch zone。
5. `changeIndex` 始终表示本次有效互动对应的变化项索引，不是视觉帧索引。
6. 到末张后的后续有效点击继续提交末项索引，但画面不循环。
7. 取消选择、切换道具、强制停用、surface handoff、页面重建或应用重启会结束选择 session；重新选择从默认帧开始。
8. 连续记录按当前 tool session 隔离，图片索引不参与 normal/rapid 判断。

Web 和 PC 必须按同一 v2 profile 计算图片索引、声音、效果和事件事实，不得增加按具体 `local-*` ID 的行为分支。

### definition v3 与图运行

- 运行投影中的稳定图片 ID 映射到渲染帧；初始图片是唯一真实入口，初始连接给出第一组等待候选，不生成额外“初始操作”。
- 完整鼠标点击先冻结按下前显示的图片，再执行按下动作；正常松开执行松开动作、沿后继连接继续，并依据冻结图片和彩蛋事实决定一次本地反馈输出。无效或取消点击恢复按下前图片，不执行松开动作、不推进该点击、不提交模型事实。
- 延时切换在进入等待位置时启动；时间到达执行“图片不变／显示图片”动作并继续连接。按下中的点击占有等待位置，同级延时不得插入该次点击；旧等待位置或旧 session 的计时器不能改变新图。
- 无后继时保持当前图片；自连接、回连和不同触发走向使用相同连接规则。范围变化只改变显示尺寸，不改变当前稳定图片 ID。
- 普通音效与彩蛋使用原有本地表现链；彩蛋命中替代普通反馈。冻结图片描述为空且未命中彩蛋时，本地图片和声音照常执行，不向 Host 提交模型反馈事件。

## 跨端、提示词与隐私

### desktopContract 与 NEKO-PC

- Web projector 把 definition v2/v3 投影为严格 descriptor；用户互动描述正文不进入 descriptor。
- definition、desktop descriptor 和本地互动 payload 必须携带公开目录对应的内容 revision；Python 只按完全相同的当前 record revision 解释 v2 图片索引或 v3 稳定图片 ID 及彩蛋事实，过期互动直接拒绝，不能用新记录解释旧画面。服务端拒绝不会倒回已经正常完成的本地切图；旧 revision 的刷新和跨端交接需按后续闭环验收。
- PC consumer 严格校验 v2 两种固定切图或 v3 完整交互图，以及各自的有序帧、可选声音、chance、effect 和资源闭包。
- PC 只保存当前选择 session 的图片索引或稳定图片 ID、等待位置与计时器，不保存本地 record 或互动描述正文。
- deactivate、dispose、renderer reload 和 surface handoff 必须清理未完成 press、timer、effect、sound 和旧 generation。
- surface lease 下发布本地 descriptor 前，要向权威公开列表核对 ID、revision、版本化资源 URL、v2 切图方式或 v3 图结构，以及可选音效和彩蛋概率/资源语义；无论 lease 与页面状态谁先到，首次发布和重发都不能绕过校验。已删除 ID 发布 inactive，任一内容过期只请求 renderer 刷新，不能发送旧 descriptor；同一 lease 下较新的页面状态必须替代尚未完成的旧校验。
- 列表暂时请求失败不能解释为删除，也不能回流未经确认的旧本地 descriptor；显式目录失效事件若撞上在途 GET，必须废弃其快照并在结束后再发起一次新 GET。

### Host 与 Python

本地道具提交固定事件事实：

- `toolId = local-<uuid-v4>`
- `actionId = interact`
- `target = avatar`
- `intensity = normal | rapid`
- `touchZone = ear | head | face | body`
- v2：`changeIndex = 非负安全整数`；v3：`imageId = 按下前冻结的稳定图片 ID`，两者互斥
- `specialTriggered = 明确布尔值`，仅在该 definition 声明彩蛋时存在

Host 只做静态 wire 校验和现有 dispatch/cooldown/ack 生命周期，不持有本地记录。Python 在消耗互动冷却前通过同进程 store 读取权威 record，复验 revision、v2 索引或 v3 图片 ID、彩蛋字段：

- 重复或仍在冷却期的事件只做 record/revision/索引轻量校验；冷却判断、可能进入提示词的事件逐字节核验资源摘要、冷却提交必须由同一会话门串行化，核验失败不消耗冷却；提示词只能使用这次严格核验得到的 record；
- 会话门里只允许出现判定与去重登记，**任何回执都必须出门之后再发**。冷却是连击时的高频分支，而回执走 WebSocket，把这次 `await` 关在门内会让下行一有背压就把后续每一次互动堵在门口，包括冷却窗口结束后第一个本该被接受的互动。同理，延迟恢复期间权威读取抛出的维护态错误必须被互动链路吸收，不能穿透到上层；

- 未命中彩蛋时，v2 只选择 `changeIndex` 对应的变化图片描述；v3 只选择按下前 `imageId` 对应的图片描述；
- 命中彩蛋时只选择彩蛋互动描述；
- 选中描述为空时不调用模型，也不消耗互动冷却；
- 记录缺失、损坏、索引越界、图片 ID 不属于该记录或彩蛋事实不一致时返回 `invalid_payload`；
- 不能回退到猫爪、第一张图片、普通点击或其它描述。

本地道具即时提示词只使用权威记录中本次选中的用户互动描述原文，不拼名称、事件字段或固定回答模板；角色身份、关系和语言仍由现有会话提供。memory note 与已有道具一致，面向角色使用第二人称事件记法，只保存用户称呼和安全显示名称，不写强度、触点、彩蛋状态或用户互动描述；去重 key 使用稳定本地 ID，rank 固定为 `1`。

图片和音频不发送给模型。命中的图片或彩蛋提示词会作为本次互动新增文本发送给模型；使用远程模型时会随请求发送，创建页必须明确告知。

## 生命周期与故障语义

| 场景 | 必须保持的结果 |
| --- | --- |
| 创建成功 | 当前管理目录立即加入新 ID，随后 GET 校准；不自动装备，不改任一 surface 槽位。有效 v3 同时可进入运行 registry，等待用户自行装备。 |
| 创建响应不确定 | 用本次创建会话的稳定 ID 刷新权威列表；该 ID 已存在时，必须由同 ID、同完整内容的幂等 POST 明确确认才按原提交创建成功收口，不能只凭 ID 存在关闭表单。无法确认则保留表单，用户再次保存仍复用同一 ID；再次保存的内容若已变化，后端必须与已存在记录判定冲突，不能静默丢弃新内容。 |
| 修改成功 | 同 ID 管理条目被替换并刷新。v2 保存成 v3 时保留槽位 ID，以新 v3 definition/revision 替换旧 v2 内容并重建选择 session；槽位顺序不变。 |
| 修改响应不确定 | 读取同 ID 详情和列表，以 revision 与提交内容判断原提交是否成功；最终 registry 必须保留最后一次成功列表刷新得到的更新版本，不能再用较早读取的详情覆盖；不能盲目重试产生分叉。 |
| 修改 revision 冲突 | 保持修改页打开，载入并显示最新权威详情与 revision，明确提示内容已变化；不把过期草稿或文件猜测合并到新版本。 |
| 创建或修改暂存清理失败 | 保留原操作失败结果并将存储标记为待恢复；后续变更必须先清理 `.uploading` / `.updating`，清理仍失败时不得继续写入或绕过总量限制。 |
| 修改发布和备份回滚均失败 | 保留 `.backup` 并将存储标记为待恢复；后续变更必须先恢复原正式记录，不能在正式目录缺失时创建同 ID 新记录。 |
| 删除成功 | 精确移除该 ID 的目录、registry、当前使用态和当前 surface 已保存槽位，并退出该道具的修改页。 |
| 删除响应不确定 | 权威 GET 确认 ID 已不存在才按成功收口；GET 失败或 ID 仍在则保留真实状态。 |
| 另一／隐藏 surface 观察到列表缺项 | 先停用不可运行的当前选择，再请求同 ID 详情；仅 `tool_not_found` 清理该 surface 的持久化槽位，坏记录或暂时失败继续保留。迟到确认不得清理已经变化的新状态。 |
| 单条坏 record | 只隔离该项并记录日志；内置道具和其它本地道具继续工作。 |
| 资源加载/解码失败 | 结束并清理本次表现，不破坏 Pet、页面或其它道具。 |
| 首次目录请求失败 | 显示内置道具但保留本地槽位，不用不完整目录回写 localStorage。 |
| 刷新失败 | 保留上一份有效 snapshot，并在 Manager 打开、focus 或 surface 激活时重试；这些激活信号与旧 GET 重叠时，必须废弃旧结果并在其结束后补一次新 GET。 |
| 页面/renderer 销毁 | 清理 pointer、sound、effect、timer、异步回调和桌面 descriptor owner。 |
| 应用重启 | record 与资源恢复；各 surface 清洗并恢复自己的槽位；当前选择和逐次索引不恢复。 |
| 存储维护/迁移 | 创建、修改和删除明确失败，不能同时写入旧根与新根。 |

多道具之间只能通过共享的 registry/runtime 能力共存，不能共享 record、目录、图片索引、burst history、sound/effect 实例或修改 revision。

## 维护与扩展规则

### 必须保持的架构边界

1. N.E.K.O record 是本地自定义道具的唯一业务事实源。
2. 后端保存业务数据和受管理资源，不保存 AvatarToolDefinition 或 desktopContract。
3. Web catalog 负责把管理条目与可运行 definition 分开派生；registry/runtime 只执行经校验的 v2/v3 definition；页面组件只负责表单和接线。
4. PC 只消费 descriptor 和同源资源 URL，不读 record、不保存互动描述、不按本地 ID 写分支。
5. Host 只校验 wire，Python 才读取 record 并选择互动描述。
6. Full／Compact 共享目录内容但不共享槽位，不能增加隐式同步。
7. v2/v3 创建、修改和删除使用同一个 store、limits、写围栏和原子发布方式；record 版本只负责结构分派，不能复制第二套目录或发布算法。
8. 所有用户可见文案使用八 locale；用户名称和描述保留原文，不创建动态 key。

### 维护旧 v2 固定切图方式

这部分只适用于仍在运行的 record v2。v3 通用图片交互通过完整互动和连接表达流程，不再增加固定 `mode`。两个 v2 固定流程同时作为编辑器快捷预设，打开 v2 和用户主动应用这两项预设复用同一个结构生成器，但图片来源不同：v2 转换会明确代入旧默认图和旧变化图；旧 `click-advance` 按旧变化图顺序生成有限点击链，到达末项后停止切图。主动应用预设只拼流程，与当前图片数量无关，也不自动代入任何图片。主动应用时，按下切换是一个按下／松开均为“图片不变”的完整点击并自连接；依次切换是三个同样使用“图片不变”的完整点击顺序连接，第三项没有后续连接；轮播切换由三个普通延时节点形成循环，初始图片只连接第一段延时，每个延时后的等待位置都可由同一个完整点击抢占；点击后仅新增一段普通延时，延时完成只回到第一段轮播延时。具体图片动作、等待时间与是否继续或循环均由用户自行选择，不替用户虚构图片引用，也不修改内部动作模型。每次主动应用生成新的互动和连接 ID，结果只是一份可编辑的普通 v3 图。

图片流程事件与角色点击响应保持分离：图中可用的点击节点只负责执行图片动作和推进等待位置；同一次真实有效点击仍沿现有角色反馈链记录按下前图片、处理普通音效和彩蛋，并在有适用描述时提交模型事实。有限流程到达终点后保持当前图片，之后的真实点击仍能响应角色，不需要也不得为维持反馈而给末项添加虚构自连接。

如果旧 v2 确有兼容性需求要扩展第三种方式，必须同时完成：

- record mode 的严格判别结构与版本兼容判断；
- 创建/修改表单独立编辑状态和清晰文案；
- 固定 Web builder、catalog validator 和 profile interpreter；
- Web runtime 与 PC runtime 的对称状态转换；
- desktopContract producer/consumer strict decode；
- `changeIndex`、提示词含义选择和失效恢复测试。

不得用多个布尔值拼状态，不得把模式脚本存入 record，也不得为单个 mode 建第二套 pointer runtime。

### 修改 record 或 API

- 不兼容结构变化必须提升 record 版本，并明确旧版本是迁移、只读还是隔离。
- 迁移只能基于可证明事实；不能猜测旧图片的互动含义、模式或资源归属。
- 列表 DTO 保持最小公开投影。只有运行消费者真正需要的字段才能进入列表或 desktopContract。
- 新资源必须进入 record 闭包、静态 allowlist、容量计算、原子更新、删除和迁移测试。
- 不为读取失败增加宽松 fallback，不把未知字段当成未来兼容。

### 修改 UI

- 继续复用现有 Manager、三槽、独立编辑工作区和创建/修改表单。
- 简单目标不能通过新增第二套编辑器、同步状态或重复确认流程复杂化。
- 布局变化必须验证默认尺寸可完整操作、内容区按需滚动、底部操作可见、页面切换不跳位，以及亮暗主题。
- 文件选择继续使用浏览器/Electron 原生独立文件选择器，不能限制在聊天模块内模拟文件窗口。

### 修改提示词

遵循 `docs/design/avatar-tool-prompt-guidelines.md`：先确认互动事实和权威描述选择，再调整模板。不能根据图片外观、内置道具示例或资源名猜测这是喂食、身体触碰或其它互动。

## 验收与回归门禁

### 自动化

- Web：v2/v3 DTO 与详情严格解码、v3 manifest、保存后重开同构、管理目录与 v2/v3 运行 registry 派生、字段错误定位、资源保留/替换/移除、冲突处理，以及 v2 固定切图、v3 图解释器、Full catalog 和 desktopContract 回归。
- 后端：v2/v3 严格结构、稳定 ID、引用、选边、坐标、可达性、触发歧义、数量/延时限制、图片/音频、multipart 字段与上传引用、资源闭包、路径穿越、CSRF、详情隔离、同 ID POST 重试、同 ID PUT、revision 冲突、原子失败恢复、删除、维护态写围栏、总容量和坏记录隔离。
- Host/Python：local ID、v2 `changeIndex` 与 v3 `imageId` 互斥、`specialTriggered`、权威描述选择与空描述抑制、缺失/损坏记录、八语言 memory、用户原文提示词边界、cooldown 和 ack。
- PC：v1 回归、v2/v3 strict decode、固定切图与完整图运行、Web/PC 冻结图片 ID 一致、声音、chance、坏资源、deactivate/dispose、surface lease、删除和过期 descriptor。
- 跨仓：同一 v2/v3 权威输出必须通过 Web projector 与 PC consumer，并产生对应版本一致的画面和 payload 结果。
- i18n：`en/es/ja/ko/pt/ru/zh-CN/zh-TW` JSON 可解析、key 集合一致、代码引用存在。

### 实际运行

每次改变用户流程、资源、runtime、desktopContract 或生命周期时，按影响范围实际验证：

1. Compact／Full 创建 v3、保存失败保留、返回管理目录、再次打开同构及自行装备；确认创建不自动装备。
2. v2 `press-swap` 按下、松开、cancel 和范围缩放。
3. v2 `click-advance` 多图排序、有效/无效点击、末张不循环和重新选择复位。
4. v3 初始图片、点击按下/松开、延时、自连接/回连、同级竞争与取消；“轮播切换”在 Web/PC 均由同一延时竞争和点击占有语义执行，点击完成后先经过独立延时，再只回到第一段轮播延时；按下前图片有描述时只选该描述，空描述不请求模型，彩蛋只替代一次反馈。
5. 普通声音，以及彩蛋命中/未命中、独立音效/普通音效回退/静默。
6. 同 ID 修改、资源保留/替换/移除和当前 session 清理。
7. 删除当前或隐藏 surface 使用的道具，多道具之间不互相污染。
8. Compact → Full → Compact、Pet reload 和应用重启。
9. 单条坏 record、资源 404、目录请求失败和存储维护态。

仅验证 schema 或 mock DTO 不能代替真实页面、实际构建产物和 Electron/Pet 链路。

### 不受影响链路

必须继续回归四个内置道具，以及普通聊天、拖拽、最小化、教程、截图暂停、窗口隐藏、Full／Compact handoff、Pet reload 和页面销毁。平台相关改动还必须覆盖 macOS、Windows 和现有 Linux X11／Wayland／Niri 安全路径。

## 代码索引

### N.E.K.O

- `utils/avatar_tool_store.py`：record v2/v3、limits、图结构和资源校验、创建/修改/删除和恢复。
- `main_routers/avatar_tool_router.py`：列表、详情、multipart mutation API 和错误映射。
- `app/main_server/web_app.py`：私有目录初始化和安全静态资源挂载。
- `utils/config_manager/storage_roots.py`、`utils/storage/migration.py`、`utils/cloudsave_runtime/`、`main_routers/storage_location_router.py`：存储根、迁移、写围栏和诊断。
- `frontend/react-neko-chat/src/avatar-tools/manager/AvatarToolItemManager.tsx`：道具库、三槽、Compact/Full 创建修改入口，以及管理条目与可装备条目的边界。
- `frontend/react-neko-chat/src/avatar-tools/editor/AvatarToolCreatePage.tsx`：创建/修改共用表单。
- `frontend/react-neko-chat/src/avatar-tools/editor/AvatarToolEditorWorkspace.tsx`、`AvatarToolPresetPicker.tsx`：通用流程画布与数据驱动的预设菜单／只读参考卡；预设 UI 不拥有草稿生成或运行语义。
- `frontend/react-neko-chat/src/avatar-tools/editor/avatarToolInteractionEditorModel.ts`、`avatarToolEdgeRouter.ts`：普通 v3 草稿／v2 转换共用生成器、编辑校验和通用连线路由。
- `frontend/react-neko-chat/src/avatar-tools/useAvatarToolSlotReconciliation.ts`：按当前 surface 精确确认并清理已删除的本地槽位。
- `frontend/react-neko-chat/src/avatar-tools/local/localTools.ts`：v2/v3 公开/详情 DTO、v3 manifest API client 和两版本 runtime definition builder。
- `frontend/react-neko-chat/src/avatar-tools/customGraphRuntime.ts`：Web 的 v3 图状态与计时核心。
- `frontend/react-neko-chat/src/avatar-tools/useLocalAvatarToolCatalog.ts`：动态目录请求、请求代次和 snapshot 校准。
- `frontend/react-neko-chat/src/avatar-tools/catalog.ts`、`registry.ts`、`profileInterpreter.ts`、`runtime.ts`、`presentation.tsx`、`desktopContract.ts`、`protocol.ts`：通用定义、执行、表现和桌面投影。
- `frontend/react-neko-chat/src/App.tsx`、`FullChatSurface.tsx`、`avatar-tools/selection.ts`：Compact/Full 页面接线、槽位和菜单投影。
- `static/app/app-buttons.js`：Host 本地互动 wire 校验和派发。
- `config/prompts/avatar_interaction_contract.py`、`config/prompts/prompts_avatar_interaction.py`、`main_logic/core/greeting.py`、`main_logic/cross_server.py`：Python 复验、提示词、ack 和 memory。
- `static/locales/*.json`：八语言用户可见文案。

### N.E.K.O-PC

以下路径对应按职责拆分后的桌面仓。[PC #693 的预加载目录](https://github.com/Project-N-E-K-O/N.E.K.O.-PC/tree/6cd61734a019d6525e7e5cadab20697908af1156/src/preload/bridges) 直接存放同名桥接文件。主仓跨仓测试通过 `tests/helpers/desktop-preload.cjs` 区分两种布局，运行时仍由各自的桌面入口加载对应模块。

- `src/desktop-avatar-tools/contract.js`：v1/v2/v3 descriptor 严格 consumer。
- `src/desktop-avatar-tools/custom-graph-runtime.js`：PC 的 v3 图状态与计时核心。
- `src/desktop-avatar-tools/runtime.js`、`interaction-output.js`：桌面输入、帧、声音、效果和 Host payload。
- `src/desktop-avatar-tools/surface-lifecycle.js`：descriptor ownership、handoff 和 renderer guard。
- `src/preload/bridges/chat/chat-avatar-tool-bridge.js`：Full/Compact descriptor 发布、ID/资源版本校验和刷新。
- `src/preload/bridges/pet/pet-avatar-tool-adapter.js`：Pet pointer、模型 bounds、桌面 runtime 和 interaction IPC 适配。
- `src/window-manager/full-chat-window-factory.js` 为 Full 创建独立的 `persist:neko-full-chat` 分区。
