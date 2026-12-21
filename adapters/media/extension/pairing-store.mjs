// This module runs only in the extension service worker. Keep one pairing for
// this browser profile. No invitations, consent, captions or playback state.
const STORE = "companion";
const ENTRY = "desktop";

export async function importPairing(code) {
    if (typeof code !== "string" || !/^[A-Za-z0-9_-]{43}$/.test(code)) {
        throw new TypeError("Invalid pairing code");
    }
    const base64 = code.replace(/-/g, "+").replace(/_/g, "/") + "=";
    const decoded = atob(base64);
    if (btoa(decoded) !== base64) throw new TypeError("Invalid pairing code");
    const bytes = Uint8Array.from(decoded, char => char.charCodeAt(0));
    try {
        return await crypto.subtle.importKey("raw", bytes, "HKDF", false, ["deriveKey"]);
    } finally {
        bytes.fill(0);
    }
}

function access(mode, operation) {
    return new Promise((resolve, reject) => {
        const opening = indexedDB.open("neko-browser-viewing", 1);
        opening.onupgradeneeded = () => opening.result.createObjectStore(STORE);
        opening.onerror = () => reject(opening.error);
        opening.onsuccess = () => {
            const db = opening.result;
            try {
                const tx = db.transaction(STORE, mode);
                tx.onabort = () => reject(tx.error);
                const request = operation(tx.objectStore(STORE));
                tx.oncomplete = () => resolve(request.result);
            } catch (error) {
                reject(error);
            } finally {
                db.close();
            }
        };
    });
}

// Order reads and writes even if one popup closes and another opens while
// IndexedDB is still committing the previous operation.
let tail = Promise.resolve();
function ordered(mode, operation) {
    const result = tail.then(() => access(mode, operation));
    tail = result.catch(() => {});
    return result;
}

export const loadPairing = () => ordered("readonly", store => store.get(ENTRY));
export const savePairing = key => ordered("readwrite", store => store.put(key, ENTRY));
export const forgetPairing = () => ordered("readwrite", store => store.delete(ENTRY));
