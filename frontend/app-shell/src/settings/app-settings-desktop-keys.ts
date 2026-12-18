/**
 * 桌面壳的设置，在读写层里各叫什么名字、从壳的快照里怎么读、写的时候发什么。
 *
 * 独立设置窗（桌面端）里，值不在页面上，在壳那边：壳给一份快照（`desktop-settings-actions.js`
 * 的 `getSnapshot()`，另加开屏动画那一块），改的时候发 `applyPatch(key, value)` 或 `invoke(动作, payload)`。
 * 「通过壳读写」的那一种来源自己不认识任何桌面键，它照这张表做事（约定见
 * 壳那一侧的 PR Project-N-E-K-O/N.E.K.O.-PC#643，接口在 `window.nekoDesktopSettings`）。
 * 以后壳多了一项设置，在这里加一行就行。
 *
 * 表的格式：
 *   keys[名字] = {
 *     read(snapshot)                 读。快照里没有这一项时返回 undefined，不抛错
 *     write(value)                   写法一：返回 [applyPatch 的 key, 值]
 *     set(bridge, value, snapshot)   写法二：不走 applyPatch 的（要 invoke，或者要拿快照里别的值拼在一起发）
 *     available(snapshot)            这台机器上有没有这一项
 *   }                                只读的键 write、set 都没有
 *   actions[名字] = { available(snapshot), run(bridge, payload, snapshot) }
 *     不是「改一个值」的事。run 返回 boolean、{ ok, ... }，或者它们的 Promise
 *
 * 这个文件只有数据和小函数，不碰页面上别的东西；浏览器里（没有壳）加载了也没有任何效果。
 */
import type { Availability, DesktopAction, DesktopKey, SettingsHost, SettingsSnapshot, Values } from './desktop-contracts';

declare const window: SettingsHost;

export function init(): void {
    'use strict';

    const record = (value: unknown): Values => (value && typeof value === 'object' ? value as Values : {});
    // 每种底的默认配色。和 static/theme-manager.js 里登记的头两套是同一份（那边是登记表，这里是没有登记表时的后备）
    const DEFAULT_PALETTES = [
        { id: 'qingchuang', base: 'light', labelKey: 'avatarMenu.settings.appearance.palette.qingchuang', label: '晴窗', released: true },
        { id: 'xinghui', base: 'dark', labelKey: 'avatarMenu.settings.appearance.palette.xinghui', label: '星辉', released: true }
    ];
    // 这个文件唯一会去看的「页面上别的东西」：配色的登记表，有就用
    const paletteRegistry = () => {
        const theme = typeof window !== 'undefined' ? window.nekoTheme : null;
        const registry = theme && theme.palettes;
        return registry && typeof registry.list === 'function' && typeof registry.get === 'function' && typeof registry.current === 'function' ? registry : null;
    };
    const present = (value: unknown) => value !== undefined && value !== null;
    const copy = (value: unknown) => (Array.isArray(value) ? value.slice() : Object.assign({}, value));

    // 'autoLaunch.enabled' 这样的路径；中途断了就是 undefined
    function pick(snapshot: SettingsSnapshot, path: string): unknown {
        return path.split('.').reduce<unknown>((node, name) => (node && typeof node === 'object' ? (node as Values)[name] : undefined), snapshot);
    }

    const platformIs = (...names: string[]): Availability => (snapshot) => typeof snapshot.platform === 'string' && names.includes(snapshot.platform);
    const both = (first: Availability, second: Availability): Availability => (snapshot) => first(snapshot) && second(snapshot);
    const exists = (path: string): Availability => (snapshot) => present(pick(snapshot, path));

    // ── 几种常见的写法 ──

    // 开关：快照里是布尔，写的时候发布尔
    function flag(path: string, patchKey: string, when?: Availability): DesktopKey {
        return {
            read: (snapshot) => { const value = pick(snapshot, path); return present(value) ? value === true : undefined; },
            write: (value) => [patchKey, !!value],
            available: when ? both(exists(path), when) : exists(path)
        };
    }

    // 几选一：值原样读、原样发，合不合法由壳判断
    function choice(path: string, patchKey: string, when?: Availability): DesktopKey {
        return {
            read: (snapshot) => { const value = pick(snapshot, path); return present(value) ? value : undefined; },
            write: (value) => [patchKey, value],
            available: when ? both(exists(path), when) : exists(path)
        };
    }

    // 只读：对象和数组给一份拷贝，免得界面改到缓存的快照
    function readOnly(path: string, when?: Availability): DesktopKey {
        return {
            read: (snapshot) => {
                const value = pick(snapshot, path);
                if (!present(value)) return undefined;
                return typeof value === 'object' ? copy(value) : value;
            },
            available: when ? both(exists(path), when) : exists(path)
        };
    }

    // ── 开屏动画 ──
    // 它不在 getSnapshot() 里，壳把它另放在快照的 startup 这一块下面。
    const hasStartup = exists('startup');
    // 素材会不会动。照壳的 isStartupMediaAnimated（lanlan_frd 的 src/shared/startup-media.js）：视频、标了 animated 的
    //（会动的 webp、png）、GIF。壳自带的那段开屏（kind 是 'sequence'）不算：它怎么放是定死的，「播放结束后」那几项对它没有意义
    const MEDIA_EXTENSIONS = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'mp4', 'webm'];
    const mediaExtension = (asset: unknown) => {
        const extension = typeof asset === 'string' ? (asset.split('.').pop() ?? '').toLowerCase() : '';
        return MEDIA_EXTENSIONS.indexOf(extension) >= 0 ? extension : null;
    };
    const mediaAnimated = (media: Values) => media.kind === 'video' || media.animated === true || mediaExtension(media.asset) === 'gif';
    const startupLayout = (snapshot: SettingsSnapshot) => record(pick(snapshot, 'startup.layout'));
    const whole = (value: unknown) => Math.round(Number(value));

    // 屏幕占比、窗口比例、自定义宽高在壳里是一份 layout，要整份发：从快照里拿现在的那一份，换掉改的那一项。
    // 快照还没更新时连着改两项，后一次会按旧的那一份拼；宽和高因此合成一个键一起发
    function layoutPart(read: (layout: Values) => unknown, merge: (value: unknown) => Values): DesktopKey {
        return {
            read: (snapshot) => (present(pick(snapshot, 'startup.layout')) ? read(startupLayout(snapshot)) : undefined),
            set: (bridge, value, snapshot) => bridge.applyPatch('startupMediaLayout', Object.assign({}, startupLayout(snapshot), merge(value))),
            available: exists('startup.layout')
        };
    }

    const keys: Record<string, DesktopKey> = {
        // 聊天窗口
        chatSurfaceMode: choice('chatSurfaceMode', 'chatSurfaceMode'),                       // 'compact' | 'full'
        chatAutoCollapseOnEnter: flag('chatAutoCollapseOnEnter', 'chatAutoCollapseOnEnter'),
        chatFontPreset: choice('chatFontPreset', 'chatFontPreset'),                          // 'system' | 'handwritten'

        // 界面语言：换的时候壳会弹确认框，确认后各个窗口重新加载
        interfaceLanguage: choice('language', 'interfaceLanguage'),
        interfaceLanguageOptions: {
            read: (snapshot) => {
                const labels = snapshot.languageLabels;
                if (!labels || typeof labels !== 'object') return undefined;
                return Object.keys(labels).map((value) => ({ value, label: String(labels[value]) }));
            },
            available: exists('languageLabels')
        },
        interfaceLanguageChanging: readOnly('changingInterfaceLanguage'),

        // 主题：壳是三档；theme 这个键和页面里的同名，只有日间、夜间，读的是实际生效的那一个
        appearanceMode: choice('appearanceMode', 'appearanceMode'),                          // 'light' | 'dark' | 'system'
        theme: {
            read: (snapshot) => (present(snapshot.darkMode) ? (snapshot.darkMode === true ? 'dark' : 'light') : undefined),
            write: (value) => ['appearanceMode', value === 'dark' ? 'dark' : 'light'],
            available: exists('darkMode')
        },
        // 配色（晴窗、星辉……）。壳现在只记日夜，不记是哪一套：读的时候按 darkMode 推成这种底的默认配色，
        // 写的时候只把这一套建在哪种底上告诉壳（appearanceMode）。现在每种底只放出了一套，这样是够的。
        // 等哪一种底有第二套放出的配色时，壳要多存一个配色的 id、并在各个窗口之间同步，到那时这两项改成读写那个字段。
        // 页面上有配色的登记表（window.nekoTheme.palettes，static/theme-manager.js）时以它为准，
        // 没有（独立设置窗不加载那个脚本）就用下面这两套默认的。
        palette: {
            read: (snapshot) => {
                if (!present(snapshot.darkMode)) return undefined;
                const base = snapshot.darkMode === true ? 'dark' : 'light';
                const registry = paletteRegistry();
                const shown = registry ? registry.get(registry.current()) : null;
                if (shown && shown.base === base) return shown.id;
                return base === 'dark' ? 'xinghui' : 'qingchuang';
            },
            set: (bridge, value) => {
                const registry = paletteRegistry();
                const known = registry ? registry.get(value) : DEFAULT_PALETTES.find((entry) => entry.id === value);
                if (!known) return false;
                // 这一页自己有登记表：先在这一页换上并记住是哪一套，再告诉壳日夜
                if (registry) registry.set(known.id);
                return bridge.applyPatch('appearanceMode', known.base === 'dark' ? 'dark' : 'light');
            },
            available: exists('darkMode')
        },
        paletteOptions: {
            read: (snapshot) => {
                if (!present(snapshot.darkMode)) return undefined;
                const registry = paletteRegistry();
                return registry ? registry.list() : DEFAULT_PALETTES.map((entry) => Object.assign({}, entry));
            },
            available: exists('darkMode')
        },

        voiceAutoScreen: flag('voiceAutoScreen', 'voiceAutoScreen'),

        // 她以什么样子出现。启动形态选了猫咪时，壳会把离开后形态锁成猫咪（选呼吸球不生效）
        startupDefaultForm: choice('startupDefaultForm', 'startupDefaultForm'),             // 'model' | 'cat'
        goodbyeIdleAppearance: choice('goodbyeIdleAppearance', 'goodbyeIdleAppearance'),    // 'cat' | 'ball'
        catResourceGroup: choice('catResourceGroup', 'catResourceGroup'),                   // 'dev_neko' | 'yui_neko'

        // 开机自启：和页面里的两个键同名
        autostartEnabled: flag('autoLaunch.enabled', 'autoLaunch'),
        autostartSupported: readOnly('autoLaunch.supported'),

        // 窗口
        globalAlwaysOnTop: flag('globalAlwaysOnTop', 'globalAlwaysOnTop'),
        windowMode: flag('streamerMode', 'streamerMode'),                                    // 壳里的名字是 streamerMode
        serverMode: flag('isMobileMode', 'mobileMode'),                                      // 壳里的名字是手机模式
        preventSystemSleep: flag('preventSystemSleep.active', 'preventSystemSleep', (snapshot) => pick(snapshot, 'preventSystemSleep.supported') === true),
        // [ARCHIVED / ALPHA] powerSaveMode（完整节能模式）入口已随模块整体归档移除：新版本 UI 大变动导致无法如期通过验收，
        // 留待后续版本重新适配；底层兼容代码暂保留不清理，桌面端默认关闭并由 alpha flag 门控。
        // 节能探身：仅在贴边探身期间裁剪桌宠窗口（Windows/macOS），替代已归档的完整节能模式入口。
        peekPowerSaveMode: flag('petPeekPowerSaveMode.enabled', 'petPeekPowerSaveMode', (snapshot) => pick(snapshot, 'petPeekPowerSaveMode.supported') === true),

        // 贴边探身：前两个和页面里的同名。壳还没查到状态（loaded 为假）时先不给用
        edgePeekEnabled: flag('widgetMode.enabled', 'widgetModeEnabled', (snapshot) => pick(snapshot, 'widgetMode.loaded') === true),
        edgePeekStealthEnabled: flag('widgetMode.stealthEnabled', 'widgetModeStealthEnabled', (snapshot) => pick(snapshot, 'widgetMode.loaded') === true),
        edgePeekLockEnabled: flag('widgetMode.edgePeekLockEnabled', 'edgePeekLockEnabled', (snapshot) => pick(snapshot, 'widgetMode.loaded') === true),

        // 网络：壳存的是「用不用系统代理」，这里反过来
        disableProxy: {
            read: (snapshot) => (present(snapshot.useSystemProxy) ? snapshot.useSystemProxy === false : undefined),
            write: (value) => ['disableProxy', !!value],
            available: exists('useSystemProxy')
        },

        // 改了要重启的一组，各自只在对应的系统上有
        compatibilityMode: flag('compatibilityMode', 'compatibilityMode', platformIs('win32', 'linux')),
        windowsDisableWgcCapture: flag('windowsDisableWgcCapture', 'windowsDisableWgcCapture', platformIs('win32')),
        linuxForceX11: flag('linuxForceX11', 'linuxForceX11', platformIs('linux')),
        linuxUseNativeNotify: flag('linuxUseNativeNotify', 'linuxUseNativeNotify', platformIs('linux')),
        // 启动沙箱的降级状态（desktop-settings-actions.js 的 getStartupSandboxFallbackSnapshot）：
        //   { supported: boolean,        这台机器上有没有这套机制
        //     level: number,             存下来的降级等级，0 是没降级；重启后按它启动
        //     activeLevel: number,       这一次启动实际用的等级
        //     activeReason: string,      这一次为什么是这个等级
        //     externalLevel: number,     启动参数里带的沙箱开关对应的等级（大于 0 时恢复默认也关不掉它）
        //     reason: string }           存下来的等级是为什么降的
        // 恢复默认走动作 resetStartupSandboxFallback
        startupSandboxFallback: readOnly('startupSandboxFallback', platformIs('win32')),

        // 端口和快捷键：读是一整份，存走动作（ports.save、hotkeys.save）
        ports: readOnly('ports'),
        defaultPorts: readOnly('defaultPorts'),
        customUrls: readOnly('customUrls'),
        hotkeys: readOnly('hotkeys'),
        defaultHotkeys: readOnly('defaultHotkeys'),
        hotkeysEnabled: {
            read: (snapshot) => (present(snapshot.hotkeysEnabled) ? snapshot.hotkeysEnabled === true : undefined),
            set: (bridge, value) => bridge.invoke('hotkeys.setEnabled', { enabled: !!value }),
            available: exists('hotkeysEnabled')
        },

        appVersion: readOnly('version'),
        platform: readOnly('platform'),
        // { loggedIn, email, phone, displayName, avatarUrl, busy }；登录、退出走动作
        desktopAccount: readOnly('desktopAccount'),
        // 她的页面现在够不够得着（服务器模式下她被收起来了，够不着：她的那些设置都改不了）
        petAvailable: {
            read: (snapshot) => (present(snapshot.petPrefs) ? pick(snapshot, 'petPrefs.available') === true : undefined),
            available: exists('petPrefs')
        },

        // 开屏动画
        startupMediaSource: {                                                                // 'preset' | 'custom'
            read: (snapshot) => pick(snapshot, 'startup.selection.source'),
            write: (value) => ['startupMedia', { source: value }],
            available: hasStartup
        },
        startupMediaPreset: {                                                                // 'static' | 'official'
            read: (snapshot) => pick(snapshot, 'startup.selection.preset'),
            write: (value) => ['startupMedia', { preset: value }],
            available: hasStartup
        },
        // 现在用的素材：{ kind, width, height, animated }，没有就是 null。里面的地址是本机文件，网页显示不了，不带出来。
        // animated 是「会不会动」（视频也算），界面拿它决定「播放结束后」「等待特效」两行有没有
        startupMediaInfo: {
            read: (snapshot) => {
                if (!hasStartup(snapshot)) return undefined;
                const media = pick(snapshot, 'startup.media') as Values | null;
                if (!media || typeof media !== 'object') return null;
                return { kind: media.kind, width: media.width, height: media.height, animated: mediaAnimated(media) };
            },
            available: hasStartup
        },
        startupMediaScreenPercent: layoutPart((layout) => layout.screenPercent, (value) => ({ screenPercent: whole(value) })),
        // 'source' | '16:9' | '4:3' | '1:1' | '9:16' | 'custom'
        startupMediaAspectRatio: layoutPart((layout) => layout.aspectRatio, (value) => ({ aspectRatio: value })),
        startupMediaCustomSize: layoutPart(
            (layout) => ({ width: layout.customWidth, height: layout.customHeight }),
            (value) => ({ customWidth: whole(record(value).width), customHeight: whole(record(value).height) })
        ),
        startupMediaPlaybackMode: choice('startup.playbackMode', 'startupMediaPlaybackMode'),   // 'freeze' | 'black' | 'loop'
        startupMediaWaitingEffects: flag('startup.waitingEffects', 'startupMediaWaitingEffects'),
        startupMediaAlwaysOnTop: flag('startup.alwaysOnTop', 'startupMediaAlwaysOnTop'),
        startupPreviewActive: readOnly('startup.previewActive')
    };

    // ── 动作 ──

    const patch = (key: string, when?: Availability): DesktopAction => {
        const action: DesktopAction = { run: (bridge) => bridge.applyPatch(key, true) };
        if (when) action.available = when;
        return action;
    };

    const actions: Record<string, DesktopAction> = {
        // 确认框都是壳弹的；用户点了取消，答复就是没成
        resetToDefaultModel: patch('resetToDefaultModel'),
        openFeedback: patch('openFeedback'),
        accountLogin: patch('desktopAccountLogin', exists('desktopAccount')),
        accountLogout: patch('desktopAccountLogout', exists('desktopAccount')),
        // payload 是页面的 id：feedbackDevices、apiKeys、character、modelManager、voiceClone、voiceIdentity、
        // memory、knowledge、auth、storage、emoteMaker。页面是在她的窗口里打开的，她够不着时打不开
        openPage: {
            run: (bridge, pageId) => (typeof pageId === 'string' && pageId ? bridge.applyPatch('openPetPage', pageId) : false),
            available: (snapshot) => pick(snapshot, 'petPrefs.available') === true
        },
        resetStartupSandboxFallback: patch('resetStartupSandboxFallback', both(exists('startupSandboxFallback'), platformIs('win32'))),
        refreshPetPreferences: patch('refreshPetPreferences'),
        'startupMedia.reset': { run: (bridge) => bridge.applyPatch('startupMedia', null), available: hasStartup },
        // 页面拿不到本机路径：文件对象原样交给壳的预加载脚本，路径在那边取。宽高是页面量出来的
        'startupMedia.import': {
            run: (bridge, payload) => {
                const input = record(payload);
                if (!input.file || typeof bridge.importStartupMedia !== 'function') return false;
                return bridge.importStartupMedia(input.file, { width: whole(input.width), height: whole(input.height) });
            },
            available: hasStartup
        }
    };

    // 原样转给壳的（壳的 invoke）：payload 和答复各是什么，见壳那一侧 `desktop-settings-actions.js` 的 invoke 实现
    const forwarded: Record<string, Availability | null> = {
        'hotkeys.save': exists('hotkeys'),
        'hotkeys.setSession': exists('hotkeys'),
        'hotkeys.setRecording': exists('hotkeys'),
        'ports.save': exists('ports'),
        'app.restart': null,
        'remoteAccess.get': null,
        'remoteAccess.save': null,
        'remoteAccess.copy': null,
        'remoteAccess.rotate': null,
        // 试麦是在她的页面里采的音
        'micTest.start': (snapshot) => pick(snapshot, 'petPrefs.available') === true,
        'micTest.sample': (snapshot) => pick(snapshot, 'petPrefs.available') === true,
        'micTest.stop': (snapshot) => pick(snapshot, 'petPrefs.available') === true,
        'startupPreview.open': hasStartup
    };
    Object.keys(forwarded).forEach((name) => {
        actions[name] = { run: (bridge, payload) => bridge.invoke(name, payload) };
        if (forwarded[name]) actions[name].available = forwarded[name];
    });

    // 传进来的快照可能还没有（null），也可能缺字段：一律按「没有这一项」处理，不抛错
    const guarded = <T>(fn: (snapshot: SettingsSnapshot) => T, fallback: T) => (snapshot: SettingsSnapshot) => {
        try { return fn(record(snapshot)); } catch (_) { return fallback; }
    };
    Object.keys(keys).forEach((name) => {
        const def = keys[name];
        def.read = guarded(def.read, undefined);
        const available = def.available;
        def.available = available ? (snapshot) => guarded(available, false)(snapshot) === true : () => true;
        if (def.set) {
            const set = def.set;
            def.set = (bridge, value, snapshot) => set(bridge, value, record(snapshot));
        }
    });
    Object.keys(actions).forEach((name) => {
        const action = actions[name];
        const available = action.available;
        action.available = available ? (snapshot) => guarded(available, false)(snapshot) === true : () => true;
        const run = action.run;
        action.run = (bridge, payload, snapshot) => run(bridge, payload, record(snapshot));
    });

    window.NekoSettingsDesktopKeys = { keys, actions };
}
