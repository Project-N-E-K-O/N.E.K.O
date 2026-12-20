/**
 * frontend/app-shell/src/chat-host/user-avatar.ts
 * The user's own avatar, as chosen in "My Profile" on the character card page.
 *
 * The backend resolves which picture to show and answers with a short address,
 * never with image data, so it can sit on every message. `getUrl()` is null
 * until the first answer arrives and '' when there is no picture to show.
 * Changes arrive over the chat socket and, for pages of the same browser that
 * have no socket of their own, over a BroadcastChannel.
 */

export const USER_AVATAR_CHANNEL = 'neko-user-avatar' as const;
export const USER_AVATAR_UPDATED_EVENT = 'user-avatar-updated' as const;
const ENDPOINT = '/api/characters/master/avatar';

export interface UserAvatarApi {
    getUrl(): string | null;
    refresh(): Promise<void>;
}

type UserAvatarWindow = Pick<Window, 'dispatchEvent'> & {
    appUserAvatar?: UserAvatarApi;
    fetch?: typeof fetch;
    BroadcastChannel?: typeof BroadcastChannel;
    CustomEvent: typeof CustomEvent;
};

export function initUserAvatar(targetWindow?: unknown): void {
    const host = (targetWindow || globalThis) as UserAvatarWindow;
    if (host.appUserAvatar) return;
    let url: string | null = null;
    let sent = 0;
    let applied = 0;

    async function refresh(): Promise<void> {
        const request = ++sent;
        try {
            const response = await host.fetch!(ENDPOINT, { cache: 'no-store', credentials: 'same-origin' });
            const body: unknown = response.ok ? await response.json() : null;
            const next = body && typeof (body as { url?: unknown }).url === 'string' ? (body as { url: string }).url : null;
            // A failed read keeps the picture already on screen and does not void an earlier read that is still
            // on its way; an older answer never replaces a newer one.
            if (next === null || request < applied) return;
            applied = request;
            if (next === url) return;
            url = next;
            host.dispatchEvent(new host.CustomEvent(USER_AVATAR_UPDATED_EVENT));
        } catch (_) { /* Same as a failed read. */ }
    }

    host.appUserAvatar = { getUrl: () => url, refresh };
    if (typeof host.fetch === 'function') void refresh();
    if (typeof host.BroadcastChannel === 'function') {
        try {
            new host.BroadcastChannel(USER_AVATAR_CHANNEL).onmessage = () => { void refresh(); };
        } catch (_) { /* The chat socket still reports changes. */ }
    }
}
