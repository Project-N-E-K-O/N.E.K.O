// Companion to main_routers/paired_channel.py. The pairing key never goes on
// the wire. Both endpoints contribute fresh randomness on every connection.
const encode = new TextEncoder();
const decode = new TextDecoder("utf-8", { fatal: true });

async function direction(pairingKey, salt, sender, usage) {
    const key = await crypto.subtle.deriveKey({
        name: "HKDF", hash: "SHA-256", salt,
        info: encode.encode("neko/visible/v1/" + sender),
    }, pairingKey, { name: "AES-GCM", length: 256 }, false, [usage]);
    let index = 0;
    return bytes => {
        if (index >= 2 ** 32) throw new Error();
        const iv = new Uint8Array(12);
        new DataView(iv.buffer).setUint32(8, index++, false);
        return crypto.subtle[usage]({ name: "AES-GCM", iv, tagLength: 128 }, key, bytes);
    };
}

// The caller creates a new socket and immediately hands it to this function.
// Frame zero in each direction is an authenticated empty confirmation. Only
// after both confirmations do we expose the normal WebSocket text interface.
export function openPairedChannel(socket, pairingKey) {
    return new Promise((resolve, reject) => {
        const local = crypto.getRandomValues(new Uint8Array(32));
        let encrypt, decrypt, confirmed = false, stopped = false;
        let inbound = Promise.resolve(), outbound = Promise.resolve();
        let pendingBytes = 0, pendingFrames = 0;

        const channel = {
            get readyState() { return socket.readyState; },
            get bufferedAmount() { return pendingBytes + socket.bufferedAmount; },
            send(text) {
                if (stopped || socket.readyState !== 1) throw new Error();
                const bytes = encode.encode(text);
                pendingBytes += bytes.length + 16;
                outbound = outbound.then(async () => {
                    if (stopped) return;
                    const packet = await encrypt(bytes);
                    pendingBytes -= packet.byteLength;
                    if (!stopped && socket.readyState === 1) socket.send(packet);
                }).catch(fail);
            },
            close() {
                stopped = true;
                socket.close();
            },
        };

        function fail() {
            if (stopped) return;
            clearTimeout(timeout);
            channel.close();
            if (confirmed) channel.onerror?.();
            else reject(new Error("Pairing unavailable"));
        }

        async function receive(data) {
            if (stopped) return;
            if (!decrypt) {
                if (data.byteLength !== 32) throw new Error();
                const salt = new Uint8Array(64);
                salt.set(new Uint8Array(data));
                salt.set(local, 32);
                [encrypt, decrypt] = await Promise.all([
                    direction(pairingKey, salt, "extension", "encrypt"),
                    direction(pairingKey, salt, "host", "decrypt"),
                ]);
                const confirmation = await encrypt(new Uint8Array());
                if (!stopped) socket.send(confirmation);
                return;
            }
            const bytes = await decrypt(data);
            if (stopped) return;
            if (!confirmed) {
                if (bytes.byteLength !== 0) throw new Error();
                clearTimeout(timeout);
                confirmed = true;
                resolve(channel);
                return;
            }
            channel.onmessage?.({ data: decode.decode(bytes) });
        }

        const timeout = setTimeout(fail, 5000);
        socket.binaryType = "arraybuffer";
        socket.onopen = () => {
            if (stopped) return;
            try { socket.send(local); } catch { fail(); }
        };
        socket.onerror = fail;
        socket.onmessage = ({ data }) => {
            if (stopped) return;
            if (!(data instanceof ArrayBuffer) || data.byteLength > 4 * 2048 + 16 || ++pendingFrames > 16) {
                return fail();
            }
            // WebCrypto completions may otherwise reorder adjacent frames.
            inbound = inbound.then(() => receive(data)).catch(fail).finally(() => { pendingFrames--; });
        };
        socket.onclose = () => {
            // A final status can be in flight when the host closes the socket.
            inbound.then(() => {
                if (!confirmed) return fail();
                stopped = true;
                channel.onclose?.();
            });
        };
    });
}
