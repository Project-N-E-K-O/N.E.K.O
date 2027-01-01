import { afterEach, describe, expect, it, vi } from 'vitest';
import { init } from './app-proactive';
import type { ProactiveWindow } from './proactive-types';

const key = 'neko.new_user_icebreaker.v1';

function setup() {
    vi.useFakeTimers();
    vi.spyOn(console, 'log').mockImplementation(() => {});
    vi.stubGlobal('BroadcastChannel', undefined);
    vi.stubGlobal('document', new EventTarget());
    const entry: Record<string, unknown> = { started: true, completed: false, updatedAt: Date.now() };
    const days: Record<string, unknown> = { 1: entry };
    vi.stubGlobal('localStorage', { getItem: (k: string) => k === key ? JSON.stringify({ days }) : null });
    const win = Object.assign(new EventTarget(), {
        location: { pathname: '/' },
        appState: {
            proactiveChatEnabled: true, proactiveNewsChatEnabled: true, proactiveChatInterval: 60,
            proactiveFixedScheduleMode: true, _proactiveStartupDelayApplied: true,
        },
    }) as unknown as ProactiveWindow;
    vi.stubGlobal('window', win);
    init();
    const timers = vi.spyOn(globalThis, 'setTimeout');
    const delay = () => timers.mock.calls.at(-1)?.[1];
    const schedule = () => win.scheduleProactiveChat!();
    const storage = (changed = key) => win.dispatchEvent(Object.assign(new Event('storage'), { key: changed }));
    return { win, state: win.appState, entry, days, delay, schedule, storage };
}

afterEach(() => {
    vi.restoreAllMocks();
    vi.clearAllTimers();
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe('proactive scheduler after leaving the first-day seat', () => {
    it.each(['seatSkipped', 'seatInterrupted'])('ignores %s in both stored retry calculations', flag => {
        const f = setup();
        f.entry[flag] = true;
        expect(f.win.appProactive!.isNewUserIcebreakerPeriodActive!()).toBe(false);
        f.schedule();
        expect(f.delay()).toBe(60000);
        // A different gate must not re-arm a two-hour retry from this seat.
        f.state.gameRouteActive = true;
        f.schedule();
        expect(f.state.proactiveChatTimer).toBeNull();
        f.state.gameRouteActive = false;
        // A live session always blocks, but has no remaining stored delay.
        f.win.newUserIcebreaker = { getActiveSession: () => ({}) };
        f.schedule();
        expect(f.delay()).toBe(5000);
        delete f.win.newUserIcebreaker;
        f.days[2] = { updatedAt: Date.now() - 7200000 + 24000 };
        f.schedule();
        expect(f.delay()).toBe(24000);
        delete f.days[2];
        delete f.entry[flag];
        f.schedule();
        expect(f.delay()).toBe(7200000);
    });

    it('leaves a replacement timer untouched, even if chat still has a pending seat exit', () => {
        const f = setup();
        f.schedule();
        clearTimeout(f.state.proactiveChatTimer!);
        const replacement = f.state.proactiveChatTimer = setTimeout(() => {}, 90000);
        f.entry.seatInterrupted = true;
        f.storage();
        f.win.dispatchEvent(new Event('neko:yui15-seat-end'));
        expect(f.state.proactiveChatTimer).toBe(replacement);
        expect(f.delay()).toBe(90000);
    });

    it.each(['local', 'storage'])('replaces only a still-owned icebreaker retry on %s release', path => {
        const f = setup();
        const release = () => path === 'local' ? f.win.dispatchEvent(new Event('neko:yui15-seat-end')) : f.storage();
        f.schedule();
        const held = f.state.proactiveChatTimer;
        expect(f.delay()).toBe(7200000);
        release();
        expect(f.state.proactiveChatTimer).toBe(held);
        f.entry[path === 'local' ? 'seatSkipped' : 'seatInterrupted'] = true;
        f.storage('unrelated');
        expect(f.state.proactiveChatTimer).toBe(held);
        release();
        const ordinary = f.state.proactiveChatTimer;
        expect(ordinary).not.toBe(held);
        expect(f.delay()).toBe(60000);
        release();
        expect(f.state.proactiveChatTimer).toBe(ordinary);
        f.win.stopProactiveChatSchedule!();
        release();
        expect(f.state.proactiveChatTimer).toBeNull();
    });
});
