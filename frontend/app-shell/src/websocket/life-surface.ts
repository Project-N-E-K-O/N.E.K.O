import type { LifeSnapshot } from '@neko/shared-contracts';
import type { ChatSocket, WebSocketEnvironment, WsFrame } from './types';

// The renderer can mount after the handshake. Keep only this socket's last
// snapshot, never a transcript entry or a persisted copy of a role's ledger.
export function createLifeSurface({ window, S, mod }: WebSocketEnvironment, character: () => string | null) {
    let owner: ChatSocket | null = null;
    let current: LifeSnapshot | null = null;
    let undisplayed: string | null = null;

    function publish(snapshot: LifeSnapshot | null) {
        current = snapshot;
        window.__nekoLifeSurface = snapshot;
        window.dispatchEvent(new CustomEvent('neko:life-surface', { detail: snapshot }));
    }

    function reset() {
        owner = null;
        undisplayed = null;
        if (current) publish(null);
    }

    function active(socket: ChatSocket | null): socket is ChatSocket {
        return !!socket && socket === S.socket && socket.readyState === WebSocket.OPEN
            && document.documentElement?.getAttribute?.('data-neko-role-runtime') === '1'
            && !window.nekoWindowRole?.leaving && !window.nekoTerminalControl?.isReadonly();
    }

    function sync(socket: ChatSocket | null) {
        reset();
        if (!active(socket)) return;
        try {
            socket.send(JSON.stringify({ action: 'life_surface', op: 'sync' }));
        } catch { /* A closing socket must not delay the chat handshake. */ }
    }

    function receive(frame: WsFrame<'life_surface'>, socket: ChatSocket) {
        if (!active(socket) || character() !== frame.lanlan_name) return;
        if (typeof frame.revision !== 'string' || !frame.revision) {
            reset();
            return;
        }
        owner = socket;
        const snapshot = frame as LifeSnapshot;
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
            owner.send(JSON.stringify({ ...action, action: 'life_surface', revision: snapshot.revision }));
            if (action.op === 'displayed') undisplayed = null;
            return true;
        } catch { return false; }
    };

    return { reset, receive, sync };
}
