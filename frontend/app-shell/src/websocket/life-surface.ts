import type { LifeMemoryArticle, LifeSnapshot } from '@neko/shared-contracts';
import type { ChatSocket, WebSocketEnvironment, WsFrame } from './types';

// The renderer can mount after the handshake. Keep only this socket's last
// snapshot, never a transcript entry or a persisted copy of a role's ledger.
export function createLifeSurface({ window, S, mod }: WebSocketEnvironment, character: () => string | null) {
    let owner: ChatSocket | null = null;
    let current: LifeSnapshot | null = null;
    let undisplayed: string | null = null;
    let memoryRequest: { id: string; wire: string; revision: string; closed: boolean } | null = null;
    const albumReaders = new WeakMap<ChatSocket, string>();
    const pendingHandback = new WeakMap<ChatSocket, string>();
    const lastHandback = new WeakMap<ChatSocket, string>();

    // Reopening this window's album replaces its own cursor, not a sibling's.
    function albumReader(socket: ChatSocket) {
        let reader = albumReaders.get(socket);
        if (!reader) {
            reader = Array.from(crypto.getRandomValues(new Uint8Array(8)),
                byte => byte.toString(16).padStart(2, '0')).join('');
            albumReaders.set(socket, reader);
        }
        return reader;
    }

    function publish(snapshot: LifeSnapshot | null) {
        current = snapshot;
        window.__nekoLifeSurface = snapshot;
        window.dispatchEvent(new CustomEvent('neko:life-surface', { detail: snapshot }));
    }

    function reset() {
        owner = null;
        undisplayed = null;
        memoryRequest = null;
        if (current) publish(null);
    }

    function active(socket: ChatSocket | null): socket is ChatSocket {
        return !!socket && socket === S.socket && socket.readyState === WebSocket.OPEN
            && document.documentElement?.getAttribute?.('data-neko-role-runtime') === '1'
            && !window.nekoWindowRole?.leaving && !window.nekoTerminalControl?.isReadonly();
    }

    function requestSnapshot(socket: ChatSocket | null) {
        if (!active(socket)) return;
        try {
            socket.send(JSON.stringify({ action: 'life_surface', op: 'sync' }));
            // Promotion and socket rollback can satisfy a queued handback too.
            const id = pendingHandback.get(socket);
            if (id) {
                lastHandback.set(socket, id);
                pendingHandback.delete(socket);
            }
        } catch { /* A closing socket must not delay the chat handshake. */ }
    }

    function sync(socket: ChatSocket | null) {
        if (socket && socket !== S.socket) return;
        reset();
        requestSnapshot(socket);
    }

    function refreshAfterVisit() {
        const socket = S.socket;
        if (S.isSwitchingCatgirl || !socket || !pendingHandback.has(socket)) return;
        // Updates can be missed during a visit. Keep the panel mounted and
        // let receive() decide whether an unseen discovery still applies.
        requestSnapshot(socket);
    }

    function handback(socket: ChatSocket, id: unknown) {
        if (socket !== S.socket || typeof id !== 'string' || !id || lastHandback.get(socket) === id) return;
        memoryRequest = null;
        pendingHandback.set(socket, id);
        refreshAfterVisit();
    }

    // A failed preflight keeps the original socket, so it has no new onopen.
    window.addEventListener('neko-character-switch-settled', refreshAfterVisit);
    window.addEventListener('neko-visit-status-change', () => {
        if (window.nekoVisitChat?.isActive?.()) memoryRequest = null;
    });
    window.addEventListener('neko:life-memory-closed', (event: CustomEvent) => {
        if (memoryRequest && event.detail?.memory_request === memoryRequest.id) memoryRequest.closed = true;
    });

    function receive(frame: WsFrame<'life_surface'>, socket: ChatSocket) {
        if (!active(socket) || character() !== frame.lanlan_name) return;
        if (typeof frame.revision !== 'string' || !frame.revision) {
            reset();
            return;
        }
        // The original belongs to one open panel. Never publish it into the
        // role snapshot, including on a late reply to a previous request.
        const { article, album_reader: _reader, ...snapshot } = frame as LifeSnapshot & {
            article?: LifeMemoryArticle | null; album_reader?: string;
        };
        if (snapshot.op === 'show_source') {
            if (!memoryRequest || snapshot.memory_request !== memoryRequest.wire || socket !== owner) return;
            snapshot.memory_request = memoryRequest.id;
            const { closed, revision: requested } = memoryRequest;
            memoryRequest = null;
            if (S.isSwitchingCatgirl || window.nekoVisitChat?.isActive?.()) return;
            // An intervening push retires the article, not the request's
            // final desk update. Never roll back to the originally requested revision.
            if (current?.revision !== requested && snapshot.revision === requested) return;
            if (closed || snapshot.revision !== requested) {
                delete snapshot.op;
                delete snapshot.result;
                delete snapshot.memory_request;
            } else if (snapshot.result === 'ok' && article !== undefined) {
                const { memory_request, revision, lanlan_name } = snapshot;
                window.dispatchEvent(new CustomEvent('neko:life-memory', {
                    detail: { memory_request, revision, lanlan_name, article },
                }));
            }
        }
        if (socket !== owner || snapshot.lanlan_name !== current?.lanlan_name) memoryRequest = null;
        owner = socket;
        // A date refresh while minimized must not consume the single quiet
        // discovery. A different work, mode or connection cannot inherit it.
        const key = snapshot.mode === 'leisure' && snapshot.work?.complete && snapshot.work.key;
        if (!key || key !== undisplayed) undisplayed = null;
        if (key && snapshot.discover) undisplayed = key;
        publish(undisplayed && !snapshot.discover ? { ...snapshot, discover: true } : snapshot);
    }

    mod.syncLifeSurface = () => sync(S.socket);
    mod.sendLifeAction = (snapshot, action) => {
        if (action.op === 'displayed' && !undisplayed) return false;
        if (snapshot !== current || !snapshot || !active(owner) || S.isSwitchingCatgirl
            || window.nekoTerminalControl?.isHandoverPending?.()
            || character() !== snapshot.lanlan_name) return false;
        try {
            let reader: string | undefined;
            if (action.op === 'show_source') {
                if (!snapshot.can_read_memory || (action.album && !snapshot.can_browse_album)
                    || window.nekoVisitChat?.isActive?.()) return false;
                // Both chat windows start at story_1 and share the pet socket.
                // Only the initiating window can map a reply to its local reader.
                const wire = crypto.getRandomValues(new Uint32Array(4)).join('-');
                memoryRequest = { id: action.memory_request, wire, revision: snapshot.revision, closed: false };
                action = { ...action, memory_request: wire };
                if (action.album) reader = albumReader(owner);
            }
            owner.send(JSON.stringify({ ...action, action: 'life_surface', revision: snapshot.revision,
                album_reader: reader }));
            if (action.op === 'displayed') undisplayed = null;
            return true;
        } catch {
            if (action.op === 'show_source') memoryRequest = null;
            return false;
        }
    };

    return { reset, receive, sync, handback };
}
