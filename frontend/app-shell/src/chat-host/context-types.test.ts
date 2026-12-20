import { describe, expect, expectTypeOf, it } from 'vitest';
import type { ChatSurfaceMode, RestorableChatSurfaceMode } from '@neko/shared-contracts/chat-surface-protocol';
import { createChatShellStateMachine } from './bootstrap-02-shell-state-machine';
import {
    getChatHostContext, requireBinding, requireHostFields, resolveChatHostContext,
    type ChatHostBindings, type ChatHostContext,
} from './context';
import type { AvatarInteraction, DragState, HostState, ResizeState } from './host-contracts';
import type { CompactLayout } from './layout-contracts';

type IsAny<T> = 0 extends (1 & T) ? true : false;
type UntypedMember<T> = IsAny<T> extends true ? true
    : T extends (...args: infer Args) => infer Result ? IsAny<Args[number] | Result> : false;
type UntypedKeys<T> = {
    [K in keyof T]-?: true extends UntypedMember<T[K]> ? K : never;
}[keyof T];

describe('private per-window chat host', () => {
    it('keeps the domain slots, state fields and callable boundaries finite', () => {
        expectTypeOf<string extends keyof ChatHostContext ? true : false>().toEqualTypeOf<false>();
        expectTypeOf<UntypedKeys<ChatHostBindings>>().toEqualTypeOf<never>();
        expectTypeOf<UntypedKeys<HostState>>().toEqualTypeOf<never>();
        expectTypeOf<UntypedKeys<ChatHostBindings['shellStateMachine']>>().toEqualTypeOf<never>();
        expectTypeOf<UntypedKeys<ChatHostBindings['launchCoordinator']>>().toEqualTypeOf<never>();
        expectTypeOf<ChatHostContext>().not.toMatchTypeOf<ChatHostBindings>();
        expectTypeOf<{ mobileUserHeight: string }>().not.toMatchTypeOf<ChatHostContext>();
        expectTypeOf<{ compactSurfaceAnchorLocked: 1 }>().not.toMatchTypeOf<ChatHostContext>();
        expectTypeOf<{ dragState: { moved: true } }>().not.toMatchTypeOf<ChatHostContext>();
        expectTypeOf<ChatHostBindings['dragState']>().toEqualTypeOf<DragState | null>();
        expectTypeOf<ChatHostBindings['resizeState']>().toEqualTypeOf<ResizeState | null>();
        expectTypeOf<ChatHostBindings['getElectronCompactLayoutOverride']>().returns
            .toEqualTypeOf<CompactLayout | null>();
        expectTypeOf<{ width: string; height: number }>().not.toMatchTypeOf<
            Parameters<ChatHostBindings['clampCompactSurfacePosition']>[2]
        >();
        expectTypeOf<HostState['pendingAvatarInteractions']>().toEqualTypeOf<AvatarInteraction[]>();
        expectTypeOf<{ target: 'ball' }>().not.toMatchTypeOf<AvatarInteraction>();
        expectTypeOf<'minimized'>().not.toMatchTypeOf<ChatHostBindings['lastRestorableChatSurfaceMode']>();
    });

    it('resolves late bindings, distinguishes null state from missing setup and isolates hosts', () => {
        const page = {};
        const host = getChatHostContext(page);
        const readHeight = () => requireBinding(host, 'getMobileMaxHeight')();
        expect(readHeight).toThrow('missing binding: getMobileMaxHeight');
        expect(() => requireHostFields(host, 'mobileUserHeight')).toThrow('missing binding: mobileUserHeight');

        host.mobileUserHeight = null;
        host.getMobileMaxHeight = () => 320;
        requireHostFields(host, 'mobileUserHeight');
        expect(host.mobileUserHeight).toBeNull();
        expect(readHeight()).toBe(320);
        getChatHostContext(page).getMobileMaxHeight = () => 480;
        expect(readHeight()).toBe(480);
        expect(getChatHostContext({})).not.toBe(host);
        const injected = { mobileUserHeight: 160 };
        expect(resolveChatHostContext(page, injected)).toBe(injected);
        expect(getChatHostContext(page)).toBe(host);
        expect(Reflect.ownKeys(page)).toEqual([]);
    });

    it('preserves the restore mode and rejects stale snapshots across a minimize cycle', () => {
        const machine = createChatShellStateMachine({ window: {}, initialSurfaceMode: 'full' });
        expectTypeOf(machine.getState().surfaceMode).toEqualTypeOf<ChatSurfaceMode>();
        expectTypeOf(machine.getLastRestorableSurfaceMode()).toEqualTypeOf<RestorableChatSurfaceMode>();
        expectTypeOf<'closed'>().not.toMatchTypeOf<Parameters<typeof machine.requestSurfaceMode>[0]>();
        machine.requestSurfaceMode('minimized');
        expect(machine.getLastRestorableSurfaceMode()).toBe('full');
        expect(machine.applyAuthoritativeSnapshot({ seq: '10', surfaceMode: 'compact' }).applied).toBe(true);
        expect(machine.applyAuthoritativeSnapshot({ seq: '9', surfaceMode: 'full' })).toMatchObject({
            applied: false, reason: 'stale-seq',
        });
        expect(machine.getState()).toMatchObject({
            surfaceMode: 'compact', lastRestorableSurfaceMode: 'compact', lastSnapshotSeq: 10,
        });
    });
});
