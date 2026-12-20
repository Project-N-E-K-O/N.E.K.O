import { describe, expect, it, vi } from 'vitest';
import { USER_AVATAR_CHANNEL, USER_AVATAR_UPDATED_EVENT, initUserAvatar, type UserAvatarApi } from './user-avatar';

type Answer = (body: unknown, ok?: boolean) => void;

function page() {
    const answers: Answer[] = [];
    const channels: Array<{ name: string; onmessage?: () => void }> = [];
    const updated = vi.fn();
    const host = {
        fetch: vi.fn(() => new Promise((resolve) => {
            answers.push((body, ok = true) => resolve({ ok, json: async () => body }));
        })),
        BroadcastChannel: class {
            onmessage?: () => void;
            constructor(public name: string) { channels.push(this); }
        },
        CustomEvent,
        dispatchEvent: (event: Event) => { updated(event.type); return true; },
    } as Record<string, unknown> & { appUserAvatar?: UserAvatarApi };
    initUserAvatar(host);
    const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
    return { host, api: () => host.appUserAvatar!, answers, channels, updated, settle };
}

describe('the user avatar shown in chat', () => {
    it('is unknown until the backend answers, and an empty answer is not the same as unknown', async () => {
        const { api, answers, updated, settle } = page();
        expect(api().getUrl()).toBeNull();
        answers[0]({ url: '' });
        await settle();
        expect(api().getUrl()).toBe('');
        expect(updated).toHaveBeenCalledExactlyOnceWith(USER_AVATAR_UPDATED_EVENT);
    });

    it('keeps the picture on screen when a read fails, and ignores an answer that arrives late', async () => {
        const { api, answers, channels, updated, settle } = page();
        answers[0]({ url: '/a.webp' });
        await settle();

        expect(channels[0].name).toBe(USER_AVATAR_CHANNEL);
        channels[0].onmessage!();
        answers[1]({ success: false }, false);
        await settle();
        expect(api().getUrl()).toBe('/a.webp');

        void api().refresh();
        void api().refresh();
        answers[3]({ url: '/new.webp' });
        await settle();
        answers[2]({ url: '/old.webp' });
        await settle();
        expect(api().getUrl()).toBe('/new.webp');
        expect(updated).toHaveBeenCalledTimes(2);
    });

    it('uses an earlier answer when the read sent after it fails', async () => {
        const { api, answers, updated, settle } = page();
        void api().refresh();
        answers[1]({ success: false }, false);
        await settle();
        answers[0]({ url: '/new.webp' });
        await settle();
        expect(api().getUrl()).toBe('/new.webp');
        expect(updated).toHaveBeenCalledTimes(1);
    });

    it('installs once', () => {
        const { host, api } = page();
        const first = api();
        initUserAvatar(host);
        expect(api()).toBe(first);
        expect(host.fetch).toHaveBeenCalledTimes(1);
    });
});
