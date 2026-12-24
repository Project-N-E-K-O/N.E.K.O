/** Summoning a familiar, and the pages of the kinds: goes with the agency's words, under `kinds`. */
const messages = {
  about: { house: '自带，不用装', plugins: '能装它自己的插件', own: '用你自己登录的那份', models: '模型可以自己配' },
  state: {
    house: '随时能来', ready: '已经请来', signin: '要先登录', broken: '起不来', away: '还没请来', coming: '正在请',
  },
  /** On the stage and on its own page there is room to say why. */
  why: { old: '版本太旧', oldNeed: '版本太旧，要 {need} 以上', unread: '读不出它的版本', node: 'Node 版本太旧', nodeNeed: 'Node 太旧，要 {need} 以上', broken: '找到了，但没法启动', tripped: '上次没能启动' },
  who: {
    title: '让谁来',
    step: '召唤使魔 · 第 {n} 步',
    back: '返回',
    here: '请来了的',
    away: '还没请来的',
    find: '找一种',
    none: '没有叫这个的',
    go: { take: '就它了', bring: '请它来', signin: '去登录', look: '看看怎么回事' },
  },
  account: {
    pick: '用哪个账号', left: '这一周还剩', using: '{name}在用', usingMore: '{name}等 {count} 只在用', out: '用完了，{when}回来', outNow: '用完了', signin: '要重新登录', signingIn: '在等你登录',
    windowHours: '{count} 小时', windowDays: '{count} 天', noQuota: '这一种不报额度', unknown: '没查过',
    inHours: '{count} 小时后', inDays: '{count} 天后',
  },
  her: {
    house: '拿不准就选家里的，它什么都会一点',
    account: '{busy}有{who}在用，这次用{free}吧', accountPlain: '有账号正忙着，这次用闲着的吧', first: '原来那个',
    reads: '它读文件不会先问你哦',
    away: '它还没来过，要先请它来',
    signin: '它来了，可还没登录',
    old: '它的版本太旧了，更新一下吧',
    broken: '它起不来，去看看怎么回事吧',
    ready: '它随时能来',
    what: '说一句要它干什么，剩下的我来填',
    bring: '装好了，我就能看见它',
    signinHow: '在它自己的窗口里登录，我看不见你的密码',
    page: '哪个快用完了，这里一看就知道',
  },
  what: {
    title: '来干什么',
    about: '要它干什么', aboutHint: '比如：把搬家清单按重量排好，每天早上更新一次',
    fill: '替我填好下面的', filling: '正在填',
    name: '名字', nameHint: '叫它什么',
    folder: '在哪个文件夹', folderHint: '空着就用它自己的', choose: '选文件夹',
    duty: '它负责什么',
    more: '更多',
    summon: '召唤',
    using: '用「{account}」这个账号',
  },
  bring: {
    title: '请它来', signinTitle: '去登录',
    install: '装上它', installHow: '照官方的说明来装', open: '打开安装说明',
    update: '更新它', updateHow: '照官方的说明更新到 {need} 以上', updateNode: '先更新这台电脑上的 Node',
    signin: '登录', signinHow: '把命令贴到终端里，在它自己的程序里登录', signinThen: '把命令贴到终端里，打开以后输入 {then}，登完把窗口关掉',
    copy: '复制登录命令', copied: '复制好了',
    check: '看一眼来了没有', checkHow: '它一到，就能接着往下走', look: '再看一眼',
  },
  page: {
    parts: { accounts: '账号', can: '它的脾气', installed: '装在哪' },
    add: '加账号', ownOnly: '它的登录是全机一份，分不开',
    ownAccount: '本机原来的登录', noName: '没起名字的账号', byKey: '用密钥', same: '和「{name}」是同一个号', seen: '知道了',
    ownSignin: '在你自己的终端里登录',
    resets: '{when}回来', left: '还剩',
    menu: { label: '更多', check: '查一下', signin: '重新登录', rename: '改备注名', remove: '删除' },
    risk: '没有任何办法保证账号不被封',
    path: '位置', version: '版本', needs: '最低版本', inUse: '在用它的', familiars: '{count} 只使魔', help: '官方安装说明',
    can: { images: '看得懂图片', resume: '停下以后还能接着办', noImages: '看不了图片', heed: '要留神' },
    makeDefault: '新活先交给它', isDefault: '新活先交给它',
    summon: '召唤一只',
    addSecond: {
      title: '再加一个账号',
      points: ['用哪个账号由你来选', '额度用完了，不会自动换到下一个', '有的厂商不允许用多个账号绕开用量限制'],
      go: '打开终端登录', cancel: '先不加',
    },
  },
  partners: {
    title: '可以请谁帮忙', about: '勾上的这几种，{name}办事时可以自己叫来帮忙',
    outside: '它们不在我们的沙箱里，用的是那一家账号上的额度',
    from: '勾了就算，从下一件事开始', resummon: '这一只用不上，重新召唤一只时带上才算', note: '它负责什么', noteHint: '比如：审代码', entry: '可以请谁帮忙',
    ours: '我们带的', outsideTitle: '外部程序',
  },
  /** The page of the kinds in the console: which one new work goes to first, and what there is. */
  runtime: {
    first: '新活先交给', swap: '换一种', now: '正在办的活不会换', meanwhile: '它还来不了，新活先给家里的',
    outside: '用的是你自己装、自己登录的那份', reads: '读文件不会先问你，改东西前才问',
    comes: '随喵能力自带', version: '版本 {version}', using: '{count} 只使魔在用', fetched: '用到的时候再下载', how: '照官方的说明装好，再回来就能看见它', away: '还没请来的 {count} 种',
    limits: {
      title: '什么时候停下来问你', hours: '{count} 小时', messages: '{count} 条', from: '只管外部程序，改了从下一件事开始算',
      hoursName: '一件事最多连着办多久', hoursHint: '到了就停下来，问你要不要接着办', hoursUnit: '小时',
      messagesName: '一件事最多来回多少条', messagesHint: '它们不报用了多少，只能这样替你数着', messagesUnit: '条',
    },
  },
  /** What one that was sent out came back with, by how it ended. */
  came: { done: '{name}办完了', failed: '{name}没办成', blocked: '{name}卡住了', cancelled: '{name}停下了' },
}
export default messages
export type KindsMessages = typeof messages
