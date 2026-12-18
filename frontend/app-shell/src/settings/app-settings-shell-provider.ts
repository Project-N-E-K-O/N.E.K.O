/**
 * 设置读写层的一种来源：通过桌面壳的接口读写。
 *
 * 桌面端的设置窗加载后端的设置页（/settings_window）时，壳的预加载脚本给页面一个 window.nekoDesktopSettings
 * （getSnapshot / applyPatch / invoke / onChanged / onNotice / ready / importStartupMedia）。这个文件把它包成
 * NekoSettingsStore.use() 认的来源：界面还是那一套，只是值从壳那里来、写回壳那里去。
 *
 * 来源自己不认识任何桌面的键，按这个顺序找：
 *   1. window.NekoSettingsDesktopKeys.keys[key]：app-settings-desktop-keys.ts 里的表（read / write / set / available）。表可能不存在
 *   2. snapshot.petPrefs[key]：她页面里的键（壳往她页面里执行脚本读到的那一批；写的时候发 applyPatch('petPreference', { key, value })）
 *   3. 都没有：has 为假、isAvailable 为假、get 是 undefined
 * 她的页面够不着时（petPrefs.available 不是 true，比如服务器模式下），第 2 步那一批一律 isAvailable 为假。
 * 表不存在、表里某一项抛错，都不让来源坏掉。
 *
 *   const provider = NekoSettingsShellProvider.create(window.nekoDesktopSettings);
 *   await provider.start();               // 拿第一份快照、开始听壳推来的更新
 *   NekoSettingsStore.use(provider);
 */
import type { DesktopSettingsBridge, SettingsHost, SettingsSnapshot, ShellProvider, SnapshotListener, Values } from './desktop-contracts';

declare const window: SettingsHost;

export function init(): void {
    'use strict';

    if (typeof window === 'undefined' || window.NekoSettingsShellProvider) return;

    const hasOwn = (object: unknown, key: string) => !!object && typeof object === 'object' && Object.prototype.hasOwnProperty.call(object, key);

    // 快照的 petPrefs 里壳自己用的字段，不当成设置键（设备列表 microphoneDevices / speakerDevices 照常能读）
    const PET_META_KEYS = new Set([
        'available', 'loaded', 'ready', 'avatarKind', 'storeKeys', 'unavailableKeys',
        'communityEntrySupported', 'supportsIndependentAsr', 'memoryAutoReviewRepairable', 'memoryStrongRepairable'
    ]);

    // 上面那批里放出来给界面只读的：壳记的「她现在是哪种形象」，设置窗口按它选「全屏跟踪」还是「局部跟踪」
    //（独立设置窗没有形象的前缀）。值不认识时当没有
    const AVATAR_KINDS = ['live2d', 'vrm', 'mmd'];
    const READ_ONLY_META: Record<string, (prefs: Values) => unknown> = {
        avatarKind: (prefs) => (AVATAR_KINDS.indexOf(prefs.avatarKind as string) !== -1 ? prefs.avatarKind : undefined)
    };

    // 动作、写的答复统一成 { ok, ... }：true / false、{ ok }、或者它们的 Promise
    function toAnswer(result: unknown) {
        if (result === true || result === false) return { ok: result };
        if (result && typeof result === 'object') return Object.assign({}, result, { ok: (result as { ok?: unknown }).ok === true });
        return { ok: false };
    }

    function create(bridge: DesktopSettingsBridge, options?: { onSnapshot?: SnapshotListener }): ShellProvider {
        if (!bridge || typeof bridge.getSnapshot !== 'function' || typeof bridge.applyPatch !== 'function') {
            throw new Error('NekoSettingsShellProvider needs window.nekoDesktopSettings');
        }
        const opts = options || {};
        let snapshot: SettingsSnapshot = {};
        let unsubscribe: (() => void) | void | null = null;
        let unsubscribeNotice: (() => void) | void | null = null;
        const snapshotListeners = new Set<SnapshotListener>();

        const table = () => {
            const value = window.NekoSettingsDesktopKeys;
            return value && typeof value === 'object' ? value : null;
        };
        const tableKey = (key: string) => {
            const keys = table()?.keys;
            if (!keys || typeof keys !== 'object' || !hasOwn(keys, key)) return null;
            const def = keys[key];
            return def && typeof def === 'object' && typeof def.read === 'function' ? def : null;
        };
        const tableAction = (name: string) => {
            const actions = table()?.actions;
            if (!actions || typeof actions !== 'object' || !hasOwn(actions, name)) return null;
            const def = actions[name];
            return def && typeof def === 'object' && typeof def.run === 'function' ? def : null;
        };
        const petPrefs = () => (snapshot && snapshot.petPrefs && typeof snapshot.petPrefs === 'object' ? snapshot.petPrefs : null);
        const petHas = (key: string) => {
            const prefs = petPrefs();
            if (!prefs || typeof key !== 'string' || PET_META_KEYS.has(key)) return false;
            return hasOwn(prefs, key) || (Array.isArray(prefs.storeKeys) && prefs.storeKeys.indexOf(key) !== -1);
        };
        const metaValue = (key: string) => {
            const prefs = petPrefs();
            if (!prefs || !hasOwn(READ_ONLY_META, key)) return undefined;
            return READ_ONLY_META[key](prefs);
        };
        const petReachable = () => {
            const prefs = petPrefs();
            return !!prefs && prefs.available === true;
        };

        function adopt(next: unknown) {
            if (!next || typeof next !== 'object') return false;
            snapshot = next as SettingsSnapshot;
            snapshotListeners.forEach((listener) => { try { listener(snapshot); } catch (_) {} });
            return true;
        }

        function refresh() {
            return Promise.resolve(bridge.getSnapshot()).then((next) => { adopt(next); return snapshot; }, () => snapshot);
        }

        // 壳推来的新快照：换缓存，告诉界面全部重画
        function onPushed(next: unknown) {
            if (!adopt(next)) return;
            const store = window.NekoSettingsStore;
            if (store && typeof store.notifyExternalChange === 'function' && store.provider === provider.name) {
                store.notifyExternalChange(null);
            }
        }

        // 壳推来的一次性消息（保存端口后探测自定义地址不通、重启失败）：原样转给读写层，由界面决定怎么提示。
        // 读写层没有 notifyNotice 时不转
        function onNotice(notice: unknown) {
            if (!notice || typeof notice !== 'object') return;
            const store = window.NekoSettingsStore;
            if (store && typeof store.notifyNotice === 'function' && store.provider === provider.name) {
                try { store.notifyNotice(notice); } catch (_) {}
            }
        }

        // 写完以后先拉一份新快照再答复：界面收到答复会马上重读这一项，缓存得已经是新的，否则会先跳回旧值
        function settle(ok: boolean) {
            if (!ok) return Promise.resolve(false);
            return refresh().then(() => true, () => true);
        }

        function keys() {
            const out: string[] = [];
            const seen = new Set<string>();
            const add = (key: unknown) => { if (typeof key === 'string' && !seen.has(key)) { seen.add(key); out.push(key); } };
            try {
                const tableKeys = table()?.keys;
                if (tableKeys && typeof tableKeys === 'object') Object.keys(tableKeys).forEach((key) => { if (tableKey(key)) add(key); });
            } catch (_) {}
            const prefs = petPrefs();
            if (prefs) {
                Object.keys(prefs).forEach((key) => { if (!PET_META_KEYS.has(key)) add(key); });
                if (Array.isArray(prefs.storeKeys)) prefs.storeKeys.forEach(add);
                Object.keys(READ_ONLY_META).forEach((key) => { if (metaValue(key) !== undefined) add(key); });
            }
            return out;
        }

        const provider: ShellProvider = {
            name: 'shell',
            keys,
            has: (key) => !!tableKey(key) || petHas(key) || metaValue(key) !== undefined,
            isAvailable: (key) => {
                const def = tableKey(key);
                if (def) {
                    if (typeof def.available !== 'function') return true;
                    try { return def.available(snapshot) !== false; } catch (_) { return false; }
                }
                if (metaValue(key) !== undefined) return true;
                if (!petHas(key) || !petReachable()) return false;
                const unavailable = petPrefs()?.unavailableKeys;
                return !(Array.isArray(unavailable) && unavailable.indexOf(key) !== -1);
            },
            // 值都要等壳答复才算数：界面先按新值画，答复回来再对齐
            settlesLater: () => true,
            get: (key) => {
                const def = tableKey(key);
                if (def) {
                    try { return def.read(snapshot); } catch (_) { return undefined; }
                }
                if (petHas(key)) return petPrefs()?.[key];
                return metaValue(key);
            },
            // 拖动途中的预览：壳没有这条路，什么都不做（松手时 set 才真的写）
            preview: () => {},
            set: (key, value) => {
                const def = tableKey(key);
                try {
                    if (def && typeof def.set === 'function') {
                        return Promise.resolve(def.set(bridge, value, snapshot))
                            .then((result) => settle(toAnswer(result).ok), () => false);
                    }
                    if (def && typeof def.write === 'function') {
                        const patch = def.write(value);
                        if (!Array.isArray(patch) || typeof patch[0] !== 'string') return Promise.resolve(false);
                        return Promise.resolve(bridge.applyPatch(patch[0], patch[1]))
                            .then((ok) => settle(ok === true), () => false);
                    }
                    if (def) return Promise.resolve(false);   // 表里只读的键
                    if (petHas(key)) {
                        return Promise.resolve(bridge.applyPatch('petPreference', { key, value }))
                            .then((ok) => settle(ok === true), () => false);
                    }
                } catch (_) {
                    return Promise.resolve(false);
                }
                return Promise.resolve(false);
            },
            // 整份：先问壳要一份最新的，再把认识的键都读一遍
            read: () => refresh().then(() => {
                const out: Values = { provider: 'shell', available: true };
                keys().forEach((key) => { out[key] = provider.get(key); });
                return out;
            }),
            canRun: (action) => {
                const def = tableAction(action);
                if (!def) return false;
                if (typeof def.available !== 'function') return true;
                try { return def.available(snapshot) !== false; } catch (_) { return false; }
            },
            run: (action, payload) => {
                const def = tableAction(action);
                if (!def) return Promise.resolve({ ok: false });
                try {
                    return Promise.resolve(def.run(bridge, payload, snapshot)).then(toAnswer, () => ({ ok: false }));
                } catch (_) {
                    return Promise.resolve({ ok: false });
                }
            },

            // ── 给独立窗口的启动脚本用的 ──
            // 拿第一份快照、开始听壳推来的更新。拿不到快照时 reject
            start: () => Promise.resolve(bridge.getSnapshot()).then((first) => {
                if (!adopt(first)) throw new Error('the desktop shell returned no settings snapshot');
                if (!unsubscribe && typeof bridge.onChanged === 'function') {
                    unsubscribe = bridge.onChanged(onPushed);
                }
                if (!unsubscribeNotice && typeof bridge.onNotice === 'function') {
                    unsubscribeNotice = bridge.onNotice(onNotice);
                }
                return snapshot;
            }),
            stop: () => {
                if (typeof unsubscribe === 'function') unsubscribe();
                if (typeof unsubscribeNotice === 'function') unsubscribeNotice();
                unsubscribe = null;
                unsubscribeNotice = null;
            },
            getSnapshot: () => snapshot,
            onSnapshot: (listener) => {
                if (typeof listener !== 'function') return () => {};
                snapshotListeners.add(listener);
                return () => snapshotListeners.delete(listener);
            },
            bridge
        };
        if (typeof opts.onSnapshot === 'function') provider.onSnapshot(opts.onSnapshot);
        return provider;
    }

    window.NekoSettingsShellProvider = { create, PET_META_KEYS };
}
