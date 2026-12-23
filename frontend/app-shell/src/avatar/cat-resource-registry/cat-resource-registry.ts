/**
 * frontend/app-shell/src/avatar/cat-resource-registry/cat-resource-registry.ts
 * Static registry for the built-in cat appearance and voice groups.
 *
 * Strictly zero top-level side effects: all runtime storage reads, event
 * listeners, and `window.NekoCatResourceRegistry` publication occur only when
 * `initCatResourceRegistry()` executes via
 * `window.__NEKO_APP_SHELL__.initDomain('cat-resource-registry')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

export type CatResourceGroupId = 'dev_neko' | 'yui_neko';

export interface CatAppearanceInsets {
    readonly left: number;
    readonly top: number;
    readonly right: number;
    readonly bottom: number;
}

export interface CatResourceSlotResult {
    available: boolean;
    url: string | null;
    urls: string[];
    groupId: string;
    metadata: Record<string, any>;
}

export interface CatActionCapabilities {
    available: boolean;
    appearance?: CatResourceSlotResult[];
    voice?: CatResourceSlotResult[];
    reason: string | null;
}

export interface NekoCatResourceRegistryApi {
    readonly selectedAppearanceGroupId: CatResourceGroupId;
    readonly selectedVoiceGroupId: CatResourceGroupId;
    readonly defaultCatState: string;
    readonly stateAppearances: Readonly<Record<string, any>>;
    readonly resolveStateAppearanceUrl: (
        state: string,
        tier: string,
        pose: string,
        getDefaultUrl: () => string,
        options?: Record<string, any>,
    ) => string;
    readonly getStatePoseBaseUrl: (url: string) => string;
    readonly getAppearanceForGroup: (
        groupId: string,
        slot: string,
        options?: Record<string, any>,
    ) => CatResourceSlotResult;
    readonly getAppearanceSlotForUrl: (groupId: string, value: string) => string | null;
    readonly getAppearance: (slot: string, options?: Record<string, any>) => CatResourceSlotResult;
    readonly getAppearanceVisibleInsets: (
        url: string,
        options?: { facingRight?: boolean },
    ) => CatAppearanceInsets | null;
    readonly getAppearanceFrameBottom: (url: string) => number | null;
    readonly getAppearanceDurationMs: (url: string) => number;
    readonly getVoice: (slot: string, options?: Record<string, any>) => CatResourceSlotResult;
    readonly getActionCapabilities: (actionId: string) => CatActionCapabilities;
}

declare global {
    interface Window {
        NekoCatResourceRegistry?: any;
        __nekoCatResourceGroup?: string;
    }
}

type AppearanceEntry = string[] | { urls: string[]; metadata?: Record<string, any> };
type ResourceGroupTable = Record<CatResourceGroupId, Record<string, AppearanceEntry>>;

export function createNekoCatResourceRegistry(
    targetGlobal?: any,
): NekoCatResourceRegistryApi {
    const global: any = targetGlobal ?? (typeof window !== 'undefined' ? window : globalThis);

    const CAT_RESOURCE_GROUPS = Object.freeze({
        dev_neko: 'dev_neko' as const,
        yui_neko: 'yui_neko' as const,
    });
    const normalizeGroupId = (value: unknown): CatResourceGroupId =>
        value === CAT_RESOURCE_GROUPS.yui_neko
            ? CAT_RESOURCE_GROUPS.yui_neko
            : CAT_RESOURCE_GROUPS.dev_neko;

    function readSessionGroupId(): string | null {
        try {
            return global.sessionStorage && global.sessionStorage.getItem('neko:cat-resource-group');
        } catch (_) {
            return null;
        }
    }

    // The desktop preload supplies the authoritative value before the page is
    // ready. Plain web pages use sessionStorage as a fallback for the one
    // reload used to apply a live settings change.
    const selectedAppearanceGroupId = normalizeGroupId(
        global.__nekoCatResourceGroup || readSessionGroupId(),
    );
    const selectedVoiceGroupId = selectedAppearanceGroupId;

    function defineCatStateAppearance(
        { cat1, cat2, cat3 }: { cat1?: Record<string, any>; cat2?: Record<string, any>; cat3?: Record<string, any> } = {},
    ) {
        const defineTier = (overrides?: Record<string, any>) =>
            Object.freeze({ idle: null, hover: null, ...overrides });
        return Object.freeze({
            cat1: defineTier(cat1),
            cat2: defineTier(cat2),
            cat3: defineTier(cat3),
        });
    }

    const defaultCatState = 'happy';
    const stateAppearances: Readonly<Record<string, any>> = Object.freeze({
        [defaultCatState]: defineCatStateAppearance(),
        angry: defineCatStateAppearance({
            cat1: { idle: 'idle.cat1.angry', hover: 'click.cat1.angry' },
        }),
        sad: defineCatStateAppearance({
            cat1: {
                idle: 'idle.cat1.sad',
                hover: 'click.cat1.sad',
                reaction: Object.freeze({
                    sad: 'action.cat1.sad',
                    sad_2: 'action.cat1.sad_2',
                    cry: 'action.cat1.cry',
                }),
            },
        }),
    });

    // Union of visible pixels after frame alignment. Keep collision geometry
    // stable during playback, but select it by the actual asset, not cat tier.
    const appearanceBounds: Record<string, readonly [number, number, number, number, number, number]> = {
        'idle/cat-idle-cat1-angry.webp': [256, 256, 36, 39, 221, 247],
        'idle/cat-idle-cat1-sad.webp': [256, 256, 45, 26, 198, 247],
        'click/cat-idle-cat1-click-sad.webp': [256, 256, 45, 35, 201, 247],
        'click/cat-idle-cat1-click-angry.webp': [256, 256, 34, 36, 223, 247],
        'idle/cat-idle-cat1.webp': [256, 256, 44, 24, 198, 247],
        'idle/cat-idle-cat2.webp': [256, 256, 10, 75, 246, 204],
        'idle/cat-idle-cat3.webp': [256, 256, 26, 69, 232, 231],
        'click/cat-idle-cat1-click.webp': [256, 256, 44, 23, 199, 248],
        'click/cat-idle-cat2-click.webp': [256, 256, 10, 70, 247, 204],
        'click/cat-idle-cat3-click.webp': [256, 256, 20, 70, 232, 231],
        'drag/cat-idle-cat-move-1.webp': [256, 256, 55, 0, 223, 254],
        'drag/cat-idle-cat-move-2.webp': [256, 256, 55, 0, 208, 249],
        'drag/cat-idle-cat-move-3.webp': [256, 256, 43, 3, 210, 255],
        'drag/cat-idle-cat-move-4.webp': [256, 256, 43, 3, 208, 251],
        'drag/cat-idle-cat-move-5.webp': [256, 256, 55, 1, 208, 249],
        'movement/cat-idle-cat4-1.gif': [256, 256, 13, 29, 251, 230],
        'movement/cat-idle-cat4-2.gif': [256, 256, 11, 29, 255, 230],
        'movement/cat-idle-cat4-3.gif': [256, 256, 9, 28, 244, 228],
        'action/cat-idle-cat1-eat.webp': [256, 256, 43, 24, 235, 248],
        'action/cat-idle-cat1-happy.webp': [256, 256, 41, 23, 204, 247],
        'action/cat-idle-cat1-touch.webp': [256, 256, 29, 0, 219, 256],
        'action/cat-idle-cat1-cos-1.webp': [256, 256, 0, 1, 248, 256],
        'action/cat-idle-cat1-change.webp': [256, 256, 16, 11, 251, 256],
        'action/cat-idle-cat1-cos-2.webp': [256, 256, 41, 20, 205, 250],
        'action/cat-idle-cat1-eat-2.webp': [256, 256, 13, 0, 201, 256],
        'action/cat-idle-cat1-eat-3.webp': [256, 256, 26, 22, 232, 247],
        'action/cat-idle-cat1-laugh.webp': [256, 256, 44, 22, 205, 251],
        'action/cat-idle-cat1-lion_dance.webp': [256, 352, 37, 1, 219, 344],
        'action/cat-idle-cat1-love-1.webp': [256, 256, 26, 24, 199, 249],
        'action/cat-idle-cat1-mouse.webp': [448, 256, 2, 20, 426, 255],
        'action/cat-idle-cat1-banana.webp': [448, 256, 86, 11, 369, 256],
        'action/cat-idle-cat1-catnip-1.webp': [256, 256, 6, 16, 213, 247],
        'action/cat-idle-cat1-catnip-2.webp': [256, 256, 33, 21, 200, 247],
        'action/cat-idle-cat1-sad-3.webp': [256, 256, 28, 22, 228, 256],
        'action/cat-idle-cat1-ninjutsu.webp': [448, 256, 0, 0, 447, 253],
        'action/cat-idle-cat1-wag-1.webp': [256, 256, 31, 21, 197, 256],
        'action/cat-idle-cat1-wag-2.webp': [256, 256, 11, 22, 197, 256],
        'action/cat-idle-cat1-oiia.webp': [256, 256, 34, 26, 233, 247],
        'action/cat-idle-cat1-wave.webp': [256, 256, 39, 23, 200, 256],
        // Hiss frames share the standing CAT1 baseline after transparent padding is removed.
        'action/cat-idle-cat1-hiss.webp': [256, 256, 2, 16, 222, 247],
        'action/cat-idle-cat1-sad-1.webp': [256, 256, 42, 26, 218, 247],
        'action/cat-idle-cat1-sad-2.webp': [256, 256, 45, 25, 211, 252],
        'action/cat-idle-cat1-scared.webp': [256, 256, 13, 0, 218, 256],
        'action/cat-idle-cat1-stroke.webp': [256, 256, 42, 6, 218, 247],
        'action/cat-idle-cat1-wagging.webp': [256, 256, 0, 21, 201, 256],
        'action/cat-idle-cat2-back1-1.webp': [320, 256, 20, 7, 319, 248],
        'action/cat-idle-cat2-turn-1.webp': [448, 256, 100, 53, 354, 225],
        'action/cat-idle-cat3-turn-2.webp': [256, 256, 6, 49, 251, 234],
        'action/cat-idle-cat3-back1-1.webp': [256, 256, 29, 2, 251, 250],
        'action/cat-idle-cat3-back1-2.webp': [256, 256, 28, 22, 243, 250],
        'action/cat-idle-cat-play-1.webp': [448, 256, 66, 21, 448, 244],
    };
    const appearanceArtLayouts: Readonly<Record<string, string>> = Object.freeze({
        'action/cat-idle-cat-play-1.webp': 'wide-centered',
        'action/cat-idle-cat1-mouse.webp': 'wide-centered',
        'action/cat-idle-cat1-banana.webp': 'wide-centered',
        'action/cat-idle-cat1-ninjutsu.webp': 'wide-centered',
        'action/cat-idle-cat1-lion_dance.webp': 'tall-bottom',
        'action/cat-idle-cat2-back1-1.webp': 'wide-125-centered',
        'action/cat-idle-cat2-turn-1.webp': 'wide-centered',
    });
    const appearanceDurationsMs: Readonly<Record<string, number>> = Object.freeze({
        'idle/cat-idle-cat1-angry.webp': 5000,
        'idle/cat-idle-cat1-sad.webp': 5000,
        'click/cat-idle-cat1-click-sad.webp': 5000,
        'click/cat-idle-cat1-click-angry.webp': 5000,
        'movement/cat-idle-cat4-2.gif': 3500,
        'idle/cat-idle-cat1.webp': 7590,
        'idle/cat-idle-cat2.webp': 7410,
        'idle/cat-idle-cat3.webp': 8640,
        'click/cat-idle-cat1-click.webp': 2430,
        'click/cat-idle-cat2-click.webp': 4890,
        'click/cat-idle-cat3-click.webp': 3660,
        'drag/cat-idle-cat-move-1.webp': 13560,
        'drag/cat-idle-cat-move-2.webp': 6150,
        'drag/cat-idle-cat-move-3.webp': 7680,
        'drag/cat-idle-cat-move-4.webp': 6300,
        'drag/cat-idle-cat-move-5.webp': 6090,
        'action/cat-idle-cat1-eat.webp': 4170,
        'action/cat-idle-cat1-happy.webp': 4040,
        'action/cat-idle-cat1-touch.webp': 6040,
        'action/cat-idle-cat1-cos-1.webp': 4040,
        'action/cat-idle-cat1-change.webp': 6040,
        'action/cat-idle-cat1-cos-2.webp': 6040,
        'action/cat-idle-cat1-eat-2.webp': 5040,
        'action/cat-idle-cat1-eat-3.webp': 4040,
        'action/cat-idle-cat1-laugh.webp': 4040,
        'action/cat-idle-cat1-lion_dance.webp': 4040,
        'action/cat-idle-cat1-love-1.webp': 4040,
        'action/cat-idle-cat1-mouse.webp': 5040,
        'action/cat-idle-cat1-banana.webp': 5040,
        'action/cat-idle-cat1-catnip-1.webp': 6040,
        'action/cat-idle-cat1-catnip-2.webp': 6040,
        'action/cat-idle-cat1-sad-3.webp': 5040,
        'action/cat-idle-cat1-ninjutsu.webp': 6040,
        'action/cat-idle-cat1-wag-1.webp': 5040,
        'action/cat-idle-cat1-wag-2.webp': 5040,
        'action/cat-idle-cat1-oiia.webp': 1960,
        'action/cat-idle-cat1-wave.webp': 4040,
        'action/cat-idle-cat1-hiss.webp': 6750,
        'action/cat-idle-cat1-sad-1.webp': 4040,
        'action/cat-idle-cat1-sad-2.webp': 6040,
        'action/cat-idle-cat1-scared.webp': 4040,
        'action/cat-idle-cat1-stroke.webp': 7980,
        'action/cat-idle-cat1-wagging.webp': 4040,
        'action/cat-idle-cat2-back1-1.webp': 4040,
        'action/cat-idle-cat2-turn-1.webp': 5040,
        'action/cat-idle-cat3-turn-2.webp': 5930,
        'action/cat-idle-cat3-back1-1.webp': 5040,
        'action/cat-idle-cat3-back1-2.webp': 5390,
        'action/cat-idle-cat-play-1.webp': 3900,
    });
    const appearanceInsets = new Map<
        string,
        { normal: CatAppearanceInsets; mirrored: CatAppearanceInsets; frameBottom: number | null }
    >();
    for (const [asset, [width, height, left, top, right, bottom]] of Object.entries(appearanceBounds)) {
        const artLayout = appearanceArtLayouts[asset] || 'normal';
        const boxWidth = artLayout === 'wide-centered'
            ? 1.75
            : (artLayout === 'wide-125-centered' ? 1.25 : 1);
        const boxHeight = artLayout === 'tall-bottom' ? 1.375 : 1;
        const scale = Math.min(boxWidth / width, boxHeight / height);
        const x = (1 - width * scale) / 2;
        const y = artLayout === 'tall-bottom'
            ? 1 - height * scale
            : (1 - height * scale) / 2;
        const normal: CatAppearanceInsets = Object.freeze({
            left: x + left * scale,
            top: y + top * scale,
            right: 1 - (x + right * scale),
            bottom: 1 - (y + bottom * scale),
        });
        const mirrored: CatAppearanceInsets = Object.freeze({
            ...normal,
            left: normal.right,
            right: normal.left,
        });
        const frameBottom = asset === 'action/cat-idle-cat1-hiss.webp' ? bottom / height : null;
        appearanceInsets.set(`/static/assets/cat-resources/appearance/dev_neko/${asset}`, {
            normal,
            mirrored,
            frameBottom,
        });
    }

    function getAppearanceVisibleInsets(
        url: string,
        options: { facingRight?: boolean } = {},
    ): CatAppearanceInsets | null {
        const path = String(url || '').replace(/^https?:\/\/[^/]+/i, '').split(/[?#]/)[0];
        const entry = appearanceInsets.get(path);
        return entry ? (options.facingRight ? entry.mirrored : entry.normal) : null;
    }

    function getAppearanceFrameBottom(url: string): number | null {
        return appearanceInsets.get(normalizeResourcePath(url))?.frameBottom ?? null;
    }

    function getAppearanceDurationMs(url: string): number {
        const path = String(url || '').replace(/^https?:\/\/[^/]+/i, '').split(/[?#]/)[0];
        const prefix = '/static/assets/cat-resources/appearance/dev_neko/';
        return path.startsWith(prefix) ? appearanceDurationsMs[path.slice(prefix.length)] || 0 : 0;
    }

    const appearanceGroups: ResourceGroupTable = {
        dev_neko: {
            'idle.cat1': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1.webp'],
            'idle.cat1.angry': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1-angry.webp'],
            'idle.cat1.sad': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1-sad.webp'],
            'idle.cat2': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat2.webp'],
            'idle.cat3': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat3.webp'],
            'click.cat1': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat1-click.webp'],
            'click.cat1.angry': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat1-click-angry.webp'],
            'click.cat1.sad': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat1-click-sad.webp'],
            'click.cat2': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat2-click.webp'],
            'click.cat3': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat3-click.webp'],
            'drag.cat1': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-1.webp', '/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-2.webp'],
            'drag.cat2': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-2.webp', '/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-3.webp'],
            'drag.cat3': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-3.webp', '/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-4.webp'],
            'drag.rapid': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-5.webp'],
            'movement.cat1.walking': ['/static/assets/cat-resources/appearance/dev_neko/movement/cat-idle-cat4-1.gif'],
            'movement.cat1.stretch': ['/static/assets/cat-resources/appearance/dev_neko/movement/cat-idle-cat4-2.gif'],
            'action.cat1.hiss': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-hiss.webp'],
            'movement.cat1.interactive': ['/static/assets/cat-resources/appearance/dev_neko/movement/cat-idle-cat4-3.gif'],
            'action.cat1.eat': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-eat.webp'],
            'action.cat1.happy': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-happy.webp'],
            'action.cat1.touch': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-touch.webp'],
            'action.cat1.cosplay_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-cos-1.webp'],
            'action.cat1.change': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-change.webp'],
            'action.cat1.cosplay_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-cos-2.webp'],
            'action.cat1.eat_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-eat-2.webp'],
            'action.cat1.eat_3': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-eat-3.webp'],
            'action.cat1.laugh': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-laugh.webp'],
            'action.cat1.lion_dance': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-lion_dance.webp'], metadata: { artLayout: 'tall-bottom' } },
            'action.cat1.love_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-love-1.webp'],
            'action.cat1.mouse': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-mouse.webp'], metadata: { wideArt: true, artLayout: 'wide-centered' } },
            'action.cat1.banana': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-banana.webp'], metadata: { wideArt: true, artLayout: 'wide-centered' } },
            'action.cat1.catnip_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-catnip-1.webp'],
            'action.cat1.catnip_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-catnip-2.webp'],
            'action.cat1.cry': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-sad-3.webp'],
            'action.cat1.ninjutsu': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-ninjutsu.webp'], metadata: { wideArt: true, artLayout: 'wide-centered' } },
            'action.cat1.wag_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-wag-1.webp'],
            'action.cat1.wag_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-wag-2.webp'],
            'action.cat1.oiia': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-oiia.webp'],
            'action.cat1.wave': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-wave.webp'],
            'action.cat1.sad': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-sad-1.webp'],
            'action.cat1.sad_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-sad-2.webp'],
            'action.cat1.scared': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-scared.webp'],
            'action.cat1.stroke': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-stroke.webp'],
            'action.cat1.wagging': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-wagging.webp'],
            'action.cat2.back1_1': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat2-back1-1.webp'], metadata: { wideArt: true, artLayout: 'wide-125-centered' } },
            'action.cat2.turn_1': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat2-turn-1.webp'], metadata: { wideArt: true, artLayout: 'wide-centered' } },
            'action.cat3.turn_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat3-turn-2.webp'],
            'action.cat3.back1_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat3-back1-1.webp'],
            'action.cat3.back1_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat3-back1-2.webp'],
            'action.cat1.play_yarn': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat-play-1.webp'], metadata: { wideArt: true } },
            'playground.cat1.air': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-2.webp'],
        },
        yui_neko: {
            'idle.cat1': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1.webp'],
            'idle.cat1.angry': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1-angry.webp'],
            'idle.cat1.sad': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1-sad.webp'],
            'idle.cat2': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat2.webp'],
            'idle.cat3': ['/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat3.webp'],
            'click.cat1': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat1-click.webp'],
            'click.cat1.angry': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat1-click-angry.webp'],
            'click.cat1.sad': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat1-click-sad.webp'],
            'click.cat2': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat2-click.webp'],
            'click.cat3': ['/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat3-click.webp'],
            'drag.cat1': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-1.webp', '/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-2.webp'],
            'drag.cat2': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-2.webp', '/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-3.webp'],
            'drag.cat3': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-3.webp', '/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-4.webp'],
            'drag.rapid': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-5.webp'],
            'movement.cat1.walking': ['/static/assets/cat-resources/appearance/dev_neko/movement/cat-idle-cat4-1.gif'],
            'movement.cat1.stretch': ['/static/assets/cat-resources/appearance/dev_neko/movement/cat-idle-cat4-2.gif'],
            'action.cat1.hiss': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-hiss.webp'],
            'movement.cat1.interactive': ['/static/assets/cat-resources/appearance/dev_neko/movement/cat-idle-cat4-3.gif'],
            'action.cat1.eat': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-eat.webp'],
            'action.cat1.happy': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-happy.webp'],
            'action.cat1.touch': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-touch.webp'],
            'action.cat1.cosplay_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-cos-1.webp'],
            'action.cat1.change': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-change.webp'],
            'action.cat1.cosplay_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-cos-2.webp'],
            'action.cat1.eat_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-eat-2.webp'],
            'action.cat1.eat_3': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-eat-3.webp'],
            'action.cat1.laugh': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-laugh.webp'],
            'action.cat1.lion_dance': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-lion_dance.webp'], metadata: { artLayout: 'tall-bottom' } },
            'action.cat1.love_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-love-1.webp'],
            'action.cat1.mouse': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-mouse.webp'], metadata: { wideArt: true, artLayout: 'wide-centered' } },
            'action.cat1.banana': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-banana.webp'], metadata: { wideArt: true, artLayout: 'wide-centered' } },
            'action.cat1.catnip_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-catnip-1.webp'],
            'action.cat1.catnip_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-catnip-2.webp'],
            'action.cat1.cry': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-sad-3.webp'],
            'action.cat1.ninjutsu': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-ninjutsu.webp'], metadata: { wideArt: true, artLayout: 'wide-centered' } },
            'action.cat1.wag_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-wag-1.webp'],
            'action.cat1.wag_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-wag-2.webp'],
            'action.cat1.oiia': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-oiia.webp'],
            'action.cat1.wave': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-wave.webp'],
            'action.cat1.sad': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-sad-1.webp'],
            'action.cat1.sad_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-sad-2.webp'],
            'action.cat1.scared': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-scared.webp'],
            'action.cat1.stroke': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-stroke.webp'],
            'action.cat1.wagging': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-wagging.webp'],
            'action.cat2.back1_1': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat2-back1-1.webp'], metadata: { wideArt: true, artLayout: 'wide-125-centered' } },
            'action.cat2.turn_1': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat2-turn-1.webp'], metadata: { wideArt: true, artLayout: 'wide-centered' } },
            'action.cat3.turn_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat3-turn-2.webp'],
            'action.cat3.back1_1': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat3-back1-1.webp'],
            'action.cat3.back1_2': ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat3-back1-2.webp'],
            'action.cat1.play_yarn': { urls: ['/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat-play-1.webp'], metadata: { wideArt: true } },
            'playground.cat1.air': ['/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-2.webp'],
        },
    };

    const voiceGroups: ResourceGroupTable = {
        dev_neko: {
            'cat1.ambient': ['/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice1.mp3', '/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice2.mp3', '/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice3.mp3'],
            'cat1.drag': ['/static/assets/cat-resources/voice/dev_neko/interaction/cat1-voice-click.mp3'],
            'cat1.rapid_drag': ['/static/assets/cat-resources/voice/dev_neko/interaction/cat1-voice-funny.mp3'],
            'cat1.eat': ['/static/assets/cat-resources/voice/dev_neko/action/cat1-voice-eat.mp3'],
            'cat1.play_yarn': ['/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice3.mp3'],
            'cat1.hiss': ['/static/assets/cat-resources/voice/dev_neko/interaction/cat1-voice-chat-angry.mp3'],
            'cat1.oiia': ['/static/assets/cat-resources/voice/dev_neko/action/cat1-voice-oiia.wav'],
            'cat2.sleep': ['/static/assets/cat-resources/voice/dev_neko/sleep/cat2-sleep1.mp3', '/static/assets/cat-resources/voice/dev_neko/sleep/cat2-sleep2.mp3'],
            'cat3.sleep': ['/static/assets/cat-resources/voice/dev_neko/sleep/cat3-sleep1.mp3', '/static/assets/cat-resources/voice/dev_neko/sleep/cat3-sleep2.mp3'],
        },
        yui_neko: {
            'cat1.ambient': ['/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice1.mp3', '/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice2.mp3', '/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice3.mp3'],
            'cat1.drag': ['/static/assets/cat-resources/voice/dev_neko/interaction/cat1-voice-click.mp3'],
            'cat1.rapid_drag': ['/static/assets/cat-resources/voice/dev_neko/interaction/cat1-voice-funny.mp3'],
            'cat1.eat': ['/static/assets/cat-resources/voice/dev_neko/action/cat1-voice-eat.mp3'],
            'cat1.play_yarn': ['/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice3.mp3'],
            'cat1.hiss': ['/static/assets/cat-resources/voice/dev_neko/interaction/cat1-voice-chat-angry.mp3'],
            'cat1.oiia': ['/static/assets/cat-resources/voice/dev_neko/action/cat1-voice-oiia.wav'],
            'cat2.sleep': ['/static/assets/cat-resources/voice/dev_neko/sleep/cat2-sleep1.mp3', '/static/assets/cat-resources/voice/dev_neko/sleep/cat2-sleep2.mp3'],
            'cat3.sleep': ['/static/assets/cat-resources/voice/dev_neko/sleep/cat3-sleep1.mp3', '/static/assets/cat-resources/voice/dev_neko/sleep/cat3-sleep2.mp3'],
        },
    };

    const actionDependencies: Record<string, { appearance: string[]; voice: string[] }> = {
        cat1_social_ping: { appearance: [], voice: ['cat1.ambient'] },
        cat1_eat_snack: {
            appearance: ['action.cat1.eat', 'action.cat1.eat_2', 'action.cat1.eat_3'],
            voice: ['cat1.eat'],
        },
        cat1_small_move: { appearance: ['movement.cat1.walking'], voice: [] },
        cat1_play_yarn: { appearance: ['action.cat1.play_yarn'], voice: ['cat1.play_yarn'] },
        cat1_idle_random: {
            appearance: [
                'action.cat1.happy',
                'action.cat1.touch',
                'action.cat1.laugh',
                'action.cat1.love_1',
                'action.cat1.wagging',
                'action.cat1.banana',
                'action.cat1.ninjutsu',
                'action.cat1.oiia',
            ],
            voice: ['cat1.oiia'],
        },
        cat2_idle_random: { appearance: ['action.cat2.back1_1', 'action.cat2.turn_1'], voice: [] },
        cat3_idle_random: { appearance: ['action.cat3.turn_2', 'action.cat3.back1_1', 'action.cat3.back1_2'], voice: [] },
        cat2_nap_feedback: { appearance: ['idle.cat2'], voice: ['cat2.sleep'] },
        cat3_sleep_feedback: { appearance: ['idle.cat3'], voice: ['cat3.sleep'] },
        cat1_happy: { appearance: ['action.cat1.happy'], voice: [] },
        cat1_touch: { appearance: ['action.cat1.touch'], voice: [] },
        cat1_cosplay_1: { appearance: ['action.cat1.cosplay_1'], voice: [] },
        cat1_change: { appearance: ['action.cat1.change'], voice: [] },
        cat1_cosplay_2: { appearance: ['action.cat1.cosplay_2'], voice: [] },
        cat1_eat_2: { appearance: ['action.cat1.eat_2'], voice: [] },
        cat1_eat_3: { appearance: ['action.cat1.eat_3'], voice: [] },
        cat1_laugh: { appearance: ['action.cat1.laugh'], voice: [] },
        cat1_lion_dance: { appearance: ['action.cat1.lion_dance'], voice: [] },
        cat1_love_1: { appearance: ['action.cat1.love_1'], voice: [] },
        cat1_mouse: { appearance: ['action.cat1.mouse'], voice: [] },
        cat1_banana: { appearance: ['action.cat1.banana'], voice: [] },
        cat1_catnip_1: { appearance: ['action.cat1.catnip_1'], voice: [] },
        cat1_catnip_2: { appearance: ['action.cat1.catnip_2'], voice: [] },
        cat1_cry: { appearance: ['action.cat1.cry'], voice: [] },
        cat1_ninjutsu: { appearance: ['action.cat1.ninjutsu'], voice: [] },
        cat1_wag_1: { appearance: ['action.cat1.wag_1'], voice: [] },
        cat1_wag_2: { appearance: ['action.cat1.wag_2'], voice: [] },
        cat1_oiia: { appearance: ['action.cat1.oiia'], voice: ['cat1.oiia'] },
        cat1_wave: { appearance: ['action.cat1.wave'], voice: [] },
        cat1_sad: { appearance: ['action.cat1.sad'], voice: [] },
        cat1_sad_2: { appearance: ['action.cat1.sad_2'], voice: [] },
        cat1_scared: { appearance: ['action.cat1.scared'], voice: [] },
        cat1_stroke: { appearance: ['action.cat1.stroke'], voice: [] },
        cat1_wagging: { appearance: ['action.cat1.wagging'], voice: [] },
        cat2_back1_1: { appearance: ['action.cat2.back1_1'], voice: [] },
        cat2_turn_1: { appearance: ['action.cat2.turn_1'], voice: [] },
        cat3_turn_2: { appearance: ['action.cat3.turn_2'], voice: [] },
        cat3_back1_1: { appearance: ['action.cat3.back1_1'], voice: [] },
        cat3_back1_2: { appearance: ['action.cat3.back1_2'], voice: [] },
        cat1_hiss: { appearance: ['action.cat1.hiss'], voice: ['cat1.hiss'] },
        cat1_hiss_stretch: { appearance: ['movement.cat1.stretch'], voice: ['cat1.hiss'] },
    };

    function readSlot(
        groups: ResourceGroupTable,
        groupId: CatResourceGroupId,
        slot: string,
        options: Record<string, any> = {},
    ): CatResourceSlotResult {
        const entry = groups[groupId] && groups[groupId][slot];
        const urls = Array.isArray(entry) ? entry : (entry && entry.urls) || [];
        const metadata = (entry && !Array.isArray(entry) && entry.metadata) || {};
        let selectedUrl: string | null = null;
        if (urls.length) {
            if (options.random === false) {
                selectedUrl = urls[0];
            } else if (Number.isSafeInteger(options.seed)) {
                selectedUrl = urls[(options.seed >>> 0) % urls.length];
            } else {
                selectedUrl = urls[Math.floor(Math.random() * urls.length)];
            }
        }
        return {
            available: urls.length > 0,
            url: selectedUrl,
            urls: urls.slice(),
            groupId,
            metadata: Object.assign({}, metadata),
        };
    }

    function getAppearanceForGroup(
        groupId: string,
        slot: string,
        options?: Record<string, any>,
    ): CatResourceSlotResult {
        return readSlot(appearanceGroups, normalizeGroupId(groupId), slot, options);
    }

    function getAppearance(
        slot: string,
        options?: Record<string, any>,
    ): CatResourceSlotResult {
        return getAppearanceForGroup(selectedAppearanceGroupId, slot, options);
    }

    // Map alternate poses to their defaults for fallback and keyboard eligibility.
    // Hover support uses the visible bounds of the actual animation.
    const poseBases = new Map<string, string>();
    for (const [variant, base] of [
        ['idle.cat1.angry', 'idle.cat1'],
        ['idle.cat1.sad', 'idle.cat1'],
        ['click.cat1.angry', 'click.cat1'],
        ['click.cat1.sad', 'click.cat1'],
    ] as const) {
        const url = getAppearance(variant, { random: false }).url;
        const baseUrl = getAppearance(base, { random: false }).url;
        if (url && baseUrl) poseBases.set(url, baseUrl);
    }

    function getStatePoseBaseUrl(url: string): string {
        return poseBases.get(normalizeResourcePath(url)) || '';
    }

    function resolveStateAppearanceUrl(
        state: string,
        tier: string,
        pose: string,
        getDefaultUrl: () => string,
        options?: Record<string, any>,
    ): string {
        if (state === defaultCatState) return getDefaultUrl();
        const entry = stateAppearances[state]?.[tier]?.[pose];
        const slot = typeof entry === 'string' ? entry : entry?.[options?.sadVariant];
        if (typeof slot === 'string' && slot) {
            const appearance = getAppearance(slot, options);
            if (appearance.available && appearance.url) return appearance.url;
        }
        // The caller owns the original selection for this exact pose/action.
        return getDefaultUrl();
    }

    function normalizeResourcePath(value: string): string {
        if (typeof value !== 'string' || !value) return '';
        try {
            return new URL(value, global.location && global.location.href).pathname;
        } catch (_) {
            return value.split(/[?#]/, 1)[0];
        }
    }

    function getAppearanceSlotForUrl(groupId: string, value: string): string | null {
        const path = normalizeResourcePath(value);
        if (!path) return null;
        const group = appearanceGroups[normalizeGroupId(groupId)] || {};
        const slots = Object.keys(group);
        for (let index = 0; index < slots.length; index += 1) {
            const slot = slots[index];
            const entry = group[slot];
            const urls = Array.isArray(entry) ? entry : (entry && entry.urls) || [];
            if (urls.some((url) => normalizeResourcePath(url) === path)) return slot;
        }
        return null;
    }

    function getVoice(slot: string, options?: Record<string, any>): CatResourceSlotResult {
        return readSlot(voiceGroups, selectedVoiceGroupId, slot, options);
    }

    // The settings window can change the group while Pet is open. Resource
    // URLs are intentionally fixed for one page lifetime, so reload once after
    // the new group arrives and let the preload provide it on the next load.
    if (typeof global.addEventListener === 'function') {
        global.addEventListener('neko:cat-resource-group', (event: any) => {
            const nextGroupId = normalizeGroupId(event && event.detail && event.detail.group);
            if (nextGroupId === selectedAppearanceGroupId) {
                // A previous reload may have failed. Keep the fallback state
                // and persisted value aligned before returning.
                global.__nekoCatResourceGroup = nextGroupId;
                try {
                    if (global.sessionStorage) {
                        global.sessionStorage.setItem('neko:cat-resource-group', nextGroupId);
                    }
                } catch (_) {}
                return;
            }
            global.__nekoCatResourceGroup = nextGroupId;
            let persisted = false;
            try {
                if (global.sessionStorage) {
                    global.sessionStorage.setItem('neko:cat-resource-group', nextGroupId);
                    persisted = true;
                }
            } catch (_) {}
            try {
                if (persisted && global.location && typeof global.location.reload === 'function') {
                    global.location.reload();
                }
            } catch (_) {}
        });
    }

    function getActionCapabilities(actionId: string): CatActionCapabilities {
        const dependencies = actionDependencies[actionId];
        if (!dependencies) return { available: false, reason: 'unknown_action' };
        // Capability checks must be read-only: do not consume the random
        // selection used by the actual runner when it later picks a URL.
        const appearance = dependencies.appearance.map((slot) => getAppearance(slot, { random: false }));
        const voice = dependencies.voice.map((slot) => getVoice(slot, { random: false }));
        const missingAppearance = appearance.some((item) => !item.available);
        const missingVoice = voice.some((item) => !item.available);
        return {
            available: !missingAppearance && !missingVoice,
            appearance,
            voice,
            reason: missingAppearance
                ? 'appearance_unavailable'
                : (missingVoice ? 'voice_unavailable' : null),
        };
    }

    const registry: NekoCatResourceRegistryApi = Object.freeze({
        selectedAppearanceGroupId,
        selectedVoiceGroupId,
        defaultCatState,
        stateAppearances,
        resolveStateAppearanceUrl,
        getStatePoseBaseUrl,
        getAppearanceForGroup,
        getAppearanceSlotForUrl,
        getAppearance,
        getAppearanceVisibleInsets,
        getAppearanceFrameBottom,
        getAppearanceDurationMs,
        getVoice,
        getActionCapabilities,
    });
    global.NekoCatResourceRegistry = registry;
    return registry;
}

export function initCatResourceRegistry(targetGlobal?: any): NekoCatResourceRegistryApi {
    const globalObj: any = targetGlobal ?? (typeof window !== 'undefined' ? window : globalThis);
    if (globalObj.NekoCatResourceRegistry) {
        return globalObj.NekoCatResourceRegistry;
    }
    return createNekoCatResourceRegistry(globalObj);
}
