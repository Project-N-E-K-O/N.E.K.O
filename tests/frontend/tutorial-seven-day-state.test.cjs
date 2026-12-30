const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const stateApi = require('../../static/tutorial/core/seven-day-state.js');
const stateSource = fs.readFileSync(
    require.resolve('../../static/tutorial/core/seven-day-state.js'),
    'utf8'
);

function createMemoryStorage(initial = {}) {
    const values = new Map(Object.entries(initial));
    return {
        getItem(key) {
            return values.has(key) ? values.get(key) : null;
        },
        setItem(key, value) {
            values.set(key, String(value));
        },
        removeItem(key) {
            values.delete(key);
        },
    };
}

function createJsonResponse(payload, status = 200) {
    return {
        ok: status >= 200 && status < 300,
        status,
        async json() {
            return payload;
        },
    };
}

function loadBrowserStateApi({
    storage,
    fetch,
    storageBarrier = Promise.resolve(),
    mutationSecurity = null,
    clock = Date,
}) {
    const window = {
        document: {},
        location: { origin: 'http://localhost:48911' },
        localStorage: storage,
        fetch,
        console,
        __nekoStorageLocationStartupBarrier: storageBarrier,
        nekoLocalMutationSecurity: mutationSecurity,
    };
    vm.runInNewContext(stateSource, {
        window,
        globalThis: window,
        console,
        Promise,
        Date: clock,
        JSON,
        Set,
        Object,
        Number,
        String,
        Array,
        Math,
        Error,
    });
    return window.NekoSevenDayTutorialState;
}

function applyAuthoritativePut(authoritativeStore, options) {
    const body = JSON.parse(options.body);
    if (body.expectedRevision !== authoritativeStore.revision) {
        return createJsonResponse({
            ok: false,
            error_code: 'seven_day_tutorial_revision_conflict',
            ...authoritativeStore,
        }, 409);
    }
    authoritativeStore.initialized = true;
    authoritativeStore.revision += 1;
    authoritativeStore.state = body.state;
    return createJsonResponse({ ok: true, ...authoritativeStore });
}

test('legacy home completion migrates into the unified Day 1 round state once', () => {
    const storage = createMemoryStorage({
        neko_tutorial_home_yui_v1: 'true',
    });

    const state = stateApi.loadState({ storage, today: '2026-07-22' });

    assert.equal(state.version, 3);
    assert.equal(state.autoStopped, true);
    assert.deepEqual(state.completedRounds, [1]);
    assert.deepEqual(state.skippedRounds, []);
    assert.equal(state.legacyMigrationCompleted, true);

    const persisted = JSON.parse(storage.getItem(stateApi.STORAGE_KEY));
    assert.deepEqual(persisted.completedRounds, [1]);
    assert.equal(persisted.legacyMigrationCompleted, true);

    stateApi.resetRound(1, { storage, source: 'test-reset' });
    const afterReset = stateApi.loadState({ storage, today: '2026-07-22' });
    assert.deepEqual(afterReset.completedRounds, []);
    assert.equal(afterReset.manualResetRound, 1);
    assert.equal(storage.getItem('neko_tutorial_home_yui_v1'), null);
});

test('existing seven-day progress wins over legacy markers during migration', () => {
    const storage = createMemoryStorage({
        neko_tutorial_home_yui_v1: 'true',
        [stateApi.STORAGE_KEY]: JSON.stringify({
            version: 1,
            firstSeenDate: '2026-07-20',
            completedRounds: [1, 2],
            skippedRounds: [3],
        }),
    });

    const state = stateApi.loadState({ storage, today: '2026-07-22' });

    assert.deepEqual(state.completedRounds, [1, 2]);
    assert.deepEqual(state.skippedRounds, [3]);
    assert.equal(state.firstSeenDate, '2026-07-20');
});

test('legacy-only local completion cannot overwrite initialized server progress', async () => {
    const authoritativeStore = {
        initialized: true,
        revision: 3,
        state: {
            version: 2,
            firstSeenDate: '2026-07-20',
            completedRounds: [1, 2, 3],
            skippedRounds: [],
            legacyMigrationCompleted: true,
            updatedAt: '2026-07-21T00:00:00.000Z',
        },
    };
    const writes = [];
    const fetch = async (url, options = {}) => {
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            writes.push(JSON.parse(options.body));
            return applyAuthoritativePut(authoritativeStore, options);
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({ ok: true, ...authoritativeStore });
        }
        return createJsonResponse({}, 404);
    };
    const storage = createMemoryStorage({
        neko_tutorial_home_yui_v1: 'true',
    });
    const browserApi = loadBrowserStateApi({ storage, fetch });

    const state = await browserApi.ready();

    assert.deepEqual(Array.from(state.completedRounds), [1, 2, 3]);
    assert.equal(writes.length, 0);
    assert.deepEqual(
        JSON.parse(storage.getItem(stateApi.STORAGE_KEY)).completedRounds,
        [1, 2, 3]
    );
});

test('the unified scheduler advances one round on each of the first fifteen calendar days', () => {
    const storage = createMemoryStorage();
    let state = stateApi.loadState({ storage, today: '2026-07-01' });

    for (let day = 1; day <= 15; day += 1) {
        const today = `2026-07-${String(day).padStart(2, '0')}`;
        assert.equal(stateApi.getNextAutoRound(state, today), day);
        state = stateApi.markRoundOutcome(day, 'complete', { storage, today });
    }

    assert.equal(stateApi.getNextAutoRound(state, '2026-07-16'), null);
    assert.deepEqual(state.completedRounds, Array.from({ length: 15 }, (_, i) => i + 1));
});

test('fifteen cold starts trigger at most once per day and advance through Day 1-15', () => {
    const storage = createMemoryStorage();

    for (let day = 1; day <= 15; day += 1) {
        const today = `2026-07-${String(day).padStart(2, '0')}`;
        let state = stateApi.loadState({ storage, today });
        assert.equal(stateApi.getNextAutoRound(state, today), day);

        stateApi.markAutoStartReservation(day, {
            storage,
            today,
            reservationId: `cold-start-${day}`,
        });
        state = stateApi.loadState({ storage, today });
        assert.equal(stateApi.getNextAutoRound(state, today), null);

        stateApi.markRoundOutcome(day, 'complete', { storage, today });
    }

    const state = stateApi.loadState({ storage, today: '2026-07-16' });
    assert.deepEqual(state.completedRounds, Array.from({ length: 15 }, (_, i) => i + 1));
    assert.equal(stateApi.getNextAutoRound(state, '2026-07-16'), null);
});

test('calendar day delta is stable across a daylight-saving transition', () => {
    assert.equal(stateApi.getCalendarDayDelta('2026-03-07', '2026-03-09'), 2);
    assert.equal(stateApi.getCalendarDayDelta('2026-11-01', '2026-11-03'), 2);
});

test('pre-start failure rolls back only the matching unfinished auto reservation', () => {
    const storage = createMemoryStorage({
        [stateApi.STORAGE_KEY]: JSON.stringify({
            version: 2,
            firstSeenDate: '2026-07-01',
            completedRounds: [1],
            skippedRounds: [],
            lastAutoShownRound: 2,
            lastAutoShownDate: '2026-07-02',
        }),
    });

    assert.equal(stateApi.rollbackAutoStartReservation(3, {
        storage,
        today: '2026-07-02',
    }), false);
    assert.equal(stateApi.rollbackAutoStartReservation(2, {
        storage,
        today: '2026-07-02',
    }), true);

    const state = stateApi.loadState({ storage, today: '2026-07-02' });
    assert.equal(state.lastAutoShownRound, null);
    assert.equal(state.lastAutoShownDate, '');
    assert.equal(stateApi.getNextAutoRound(state, '2026-07-02'), 2);
});

test('a stale failure cannot roll back a newer matching-round reservation', () => {
    const storage = createMemoryStorage({
        [stateApi.STORAGE_KEY]: JSON.stringify({
            version: 2,
            firstSeenDate: '2026-07-01',
            completedRounds: [1],
            skippedRounds: [],
            lastAutoShownRound: 2,
            lastAutoShownDate: '2026-07-02',
            lastAutoReservationId: 'new-run',
            legacyMigrationCompleted: true,
        }),
    });

    assert.equal(stateApi.rollbackAutoStartReservation(2, {
        storage,
        today: '2026-07-02',
        reservationId: 'old-run',
    }), false);
    assert.equal(stateApi.rollbackAutoStartReservation(2, {
        storage,
        today: '2026-07-02',
        reservationId: 'new-run',
    }), true);
});

test('resetting Day 1 clears only Day 1 progress', () => {
    const storage = createMemoryStorage({
        [stateApi.STORAGE_KEY]: JSON.stringify({
            version: 2,
            firstSeenDate: '2026-07-01',
            completedRounds: [1, 2],
            skippedRounds: [3],
            lastAutoShownRound: 1,
            lastAutoShownDate: '2026-07-04',
        }),
    });

    const reset = stateApi.resetRound(1, { storage, source: 'test' });

    assert.deepEqual(reset.completedRounds, [2]);
    assert.deepEqual(reset.skippedRounds, [3]);
    assert.equal(reset.pendingRound, 1);
    assert.equal(reset.manualResetRound, 1);
    assert.equal(reset.lastAutoShownRound, null);
    assert.equal(reset.lastAutoShownDate, '');
});

test('resetting Day 2 leaves Day 1 progress untouched', () => {
    const storage = createMemoryStorage({
        [stateApi.STORAGE_KEY]: JSON.stringify({
            version: 2,
            firstSeenDate: '2026-07-01',
            completedRounds: [1, 2],
            skippedRounds: [],
            legacyMigrationCompleted: true,
        }),
    });

    const reset = stateApi.resetRound(2, { storage, source: 'test' });

    assert.deepEqual(reset.completedRounds, [1]);
    assert.equal(reset.manualResetRound, 2);
});

test('a new port origin restores the authoritative progress seeded by the previous origin', async () => {
    let authoritativeStore = {
        initialized: false,
        revision: 0,
        state: null,
    };
    const requests = [];
    const fetch = async (url, options = {}) => {
        requests.push({ url, options });
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: 'test-token' });
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            return applyAuthoritativePut(authoritativeStore, options);
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({ ok: true, ...authoritativeStore });
        }
        return createJsonResponse({}, 404);
    };

    const firstOriginStorage = createMemoryStorage({
        [stateApi.STORAGE_KEY]: JSON.stringify({
            version: 2,
            firstSeenDate: '2026-07-01',
            completedRounds: [1, 2],
            skippedRounds: [],
            legacyMigrationCompleted: true,
        }),
    });
    const firstOriginApi = loadBrowserStateApi({ storage: firstOriginStorage, fetch });
    await firstOriginApi.ready();

    assert.equal(authoritativeStore.initialized, true);
    assert.deepEqual(authoritativeStore.state.completedRounds, [1, 2]);
    assert.equal(
        requests.find(item => item.options.method === 'PUT').options.headers['X-CSRF-Token'],
        'test-token'
    );

    const fallbackPortStorage = createMemoryStorage();
    const fallbackPortApi = loadBrowserStateApi({ storage: fallbackPortStorage, fetch });
    const restored = await fallbackPortApi.ready();

    assert.deepEqual(Array.from(restored.completedRounds), [1, 2]);
    assert.equal(restored.firstSeenDate, '2026-07-01');
    assert.deepEqual(
        JSON.parse(fallbackPortStorage.getItem(stateApi.STORAGE_KEY)).completedRounds,
        [1, 2]
    );
});

test('mutations are queued to the authoritative store after initial synchronization', async () => {
    const writes = [];
    const storage = createMemoryStorage();
    const fetch = async (url, options = {}) => {
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            const body = JSON.parse(options.body);
            assert.equal(body.expectedRevision, writes.length);
            const state = body.state;
            writes.push(state);
            return createJsonResponse({ ok: true, initialized: true, revision: writes.length, state });
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({ ok: true, initialized: false, revision: 0, state: null });
        }
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: 'test-token' });
        }
        return createJsonResponse({}, 404);
    };
    const browserApi = loadBrowserStateApi({ storage, fetch });
    await browserApi.ready();

    browserApi.markRoundOutcome(1, 'complete');
    browserApi.markRoundOutcome(2, 'skip');
    await browserApi.flush();

    assert.deepEqual(Array.from(writes.at(-1).completedRounds), [1]);
    assert.deepEqual(Array.from(writes.at(-1).skippedRounds), [2]);
});

test('first authoritative state creation does not wait on pageConfigReady mutation helper', async () => {
    const requests = [];
    let getMutationHeadersCalls = 0;
    const fetch = async (url, options = {}) => {
        requests.push({ url, options });
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            const body = JSON.parse(options.body);
            return createJsonResponse({
                ok: true,
                initialized: true,
                revision: 1,
                state: body.state,
            });
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({ ok: true, initialized: false, revision: 0, state: null });
        }
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: 'first-run-token' });
        }
        return createJsonResponse({}, 404);
    };
    const browserApi = loadBrowserStateApi({
        storage: createMemoryStorage(),
        fetch,
        mutationSecurity: {
            peekCachedToken() {
                return '';
            },
            getMutationHeaders() {
                getMutationHeadersCalls += 1;
                return new Promise(() => {});
            },
        },
    });

    let timeoutId;
    try {
        await Promise.race([
            browserApi.ready(),
            new Promise((_, reject) => {
                timeoutId = setTimeout(
                    () => reject(new Error('first-run state creation must not wait for mutation helper')),
                    1000,
                );
            }),
        ]);
    } finally {
        clearTimeout(timeoutId);
    }

    const putRequest = requests.find(item => item.options.method === 'PUT');
    assert.ok(putRequest);
    assert.equal(putRequest.options.headers['X-CSRF-Token'], 'first-run-token');
    assert.equal(getMutationHeadersCalls, 0);

    browserApi.markRoundOutcome(1, 'complete');
    await browserApi.flush();

    const pageConfigRequests = requests.filter(item => item.url === '/api/config/page_config');
    const putRequests = requests.filter(item => item.options.method === 'PUT');
    assert.equal(pageConfigRequests.length, 1);
    assert.equal(putRequests.length, 2);
    assert.equal(putRequests[1].options.headers['X-CSRF-Token'], 'first-run-token');
});

test('a rejected cached token is refreshed once after a backend restart', async () => {
    const requests = [];
    let activeToken = 'initial-token';
    let helperToken = activeToken;
    let refreshTokenCalls = 0;
    let revision = 0;
    const fetch = async (url, options = {}) => {
        requests.push({ url, options });
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            if (options.headers['X-CSRF-Token'] !== activeToken) {
                return createJsonResponse({ error_code: 'csrf_validation_failed' }, 403);
            }
            revision += 1;
            const body = JSON.parse(options.body);
            return createJsonResponse({
                ok: true,
                initialized: true,
                revision,
                state: body.state,
            });
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({ ok: true, initialized: false, revision: 0, state: null });
        }
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: activeToken });
        }
        return createJsonResponse({}, 404);
    };
    const browserApi = loadBrowserStateApi({
        storage: createMemoryStorage(),
        fetch,
        mutationSecurity: {
            peekCachedToken() {
                return helperToken;
            },
            async refreshToken() {
                refreshTokenCalls += 1;
                const response = await fetch('/api/config/page_config', { cache: 'no-store' });
                const payload = await response.json();
                helperToken = payload.autostart_csrf_token;
                return helperToken;
            },
        },
    });

    await browserApi.ready();
    activeToken = 'restarted-backend-token';
    browserApi.markRoundOutcome(1, 'complete');
    await browserApi.flush();
    browserApi.markRoundOutcome(2, 'complete');
    await browserApi.flush();

    const pageConfigRequests = requests.filter(item => item.url === '/api/config/page_config');
    const putTokens = requests
        .filter(item => item.options.method === 'PUT')
        .map(item => item.options.headers['X-CSRF-Token']);
    assert.equal(refreshTokenCalls, 1);
    assert.equal(pageConfigRequests.length, 1);
    assert.deepEqual(putTokens, [
        'initial-token',
        'initial-token',
        'restarted-backend-token',
        'restarted-backend-token',
    ]);
});

test('a reset made during startup wins over the initial authoritative read', async () => {
    let releaseStorageBarrier;
    const storageBarrier = new Promise(resolve => {
        releaseStorageBarrier = resolve;
    });
    const writes = [];
    const fetch = async (url, options = {}) => {
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            const body = JSON.parse(options.body);
            assert.equal(body.expectedRevision, 1);
            writes.push(body.state);
            return createJsonResponse({
                ok: true,
                initialized: true,
                revision: writes.length + 1,
                state: writes.at(-1),
            });
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({
                ok: true,
                initialized: true,
                revision: 1,
                state: {
                    version: 2,
                    firstSeenDate: '2026-07-01',
                    completedRounds: [1],
                    skippedRounds: [],
                    legacyMigrationCompleted: true,
                },
            });
        }
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: 'test-token' });
        }
        return createJsonResponse({}, 404);
    };
    const browserApi = loadBrowserStateApi({
        storage: createMemoryStorage(),
        fetch,
        storageBarrier,
    });

    browserApi.resetRound(1, { source: 'startup-reset' });
    const flushed = browserApi.flush();
    releaseStorageBarrier();
    await flushed;

    assert.equal(writes.length, 1);
    assert.deepEqual(Array.from(writes[0].completedRounds), []);
    assert.equal(writes[0].manualResetRound, 1);
});

test('a mutation made during the initial server write is not overwritten', async () => {
    let releaseInitialPut;
    let initialPutStarted = false;
    let revision = 0;
    let authoritativeState = null;
    const initialPutGate = new Promise(resolve => {
        releaseInitialPut = resolve;
    });
    const fetch = async (url, options = {}) => {
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            const body = JSON.parse(options.body);
            if (!initialPutStarted) {
                initialPutStarted = true;
                await initialPutGate;
            }
            assert.equal(body.expectedRevision, revision);
            revision += 1;
            authoritativeState = body.state;
            return createJsonResponse({
                ok: true,
                initialized: true,
                revision,
                state: authoritativeState,
            });
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({ ok: true, initialized: false, revision: 0, state: null });
        }
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: 'test-token' });
        }
        return createJsonResponse({}, 404);
    };
    const browserApi = loadBrowserStateApi({ storage: createMemoryStorage(), fetch });
    while (!initialPutStarted) {
        await Promise.resolve();
    }

    browserApi.markRoundOutcome(1, 'complete');
    releaseInitialPut();
    await browserApi.flush();

    assert.deepEqual(Array.from(authoritativeState.completedRounds), [1]);
    assert.deepEqual(Array.from(browserApi.loadState().completedRounds), [1]);
});

function reminderClients(initial = {}) {
    const store = {
        initialized: true, revision: 5,
        state: {version: 3, firstSeenDate: '2026-07-01', updatedAt: '2026-07-01T00:00:00.000Z',
            legacyMigrationCompleted: true, ...initial},
    };
    let now = Date.parse('2026-07-02T00:00:00.000Z');
    class Clock extends Date {
        constructor(...args) { super(...(args.length ? args : [now++])); }
    }
    let conflicts = 0;
    const fetch = async (url, options = {}) => {
        if (url === '/api/config/page_config') return createJsonResponse({ autostart_csrf_token: 'test' });
        assert.equal(url, stateApi.SERVER_STATE_ENDPOINT);
        if (options.method !== 'PUT') return createJsonResponse({ ok: true, ...store });
        const response = applyAuthoritativePut(store, options);
        if (response.status === 409) conflicts++;
        return response;
    };
    const client = (options = {}) => loadBrowserStateApi({
        storage: createMemoryStorage(), fetch, clock: Clock, ...options,
    });
    return {store, fetch, client, conflicts: () => conflicts};
}

async function stopReminders(api) {
    api.markAutoStartReservation(1, {reservationId: 'first'});
    await api.flush();
    assert.equal(api.rollbackAutoStartReservation(1, {reservationId: 'first', stopAuto: true}), true);
    await api.flush();
}

test('later progress in a stale window keeps the opt-out after a 409', async () => {
    const {client, store, conflicts} = reminderClients();
    const a = client(), b = client();
    await Promise.all([a.ready(), b.ready()]);
    await stopReminders(a);
    assert.equal(store.revision, 7);
    assert.equal(store.state.autoStopped, true);
    b.markRoundOutcome(2, 'complete');
    await b.flush();
    assert.equal(conflicts(), 1);
    assert.equal(store.revision, 8);
    assert.equal(store.state.autoStopped, true);
    assert.deepEqual(store.state.completedRounds, [2]);
    assert.equal(b.getNextAutoRound(b.loadState(), '2099-12-31'), null);
    const fresh = client();
    assert.equal((await fresh.ready()).autoStopped, true);
    assert.equal(store.state.legacyTutorialSettled, false);
});

test('an in-flight read and subsequent queued writes cannot clear a concurrently learned stop', async () => {
    const {client, store, fetch} = reminderClients({legacyTutorialSettled: true, autoStopped: true});
    let releaseRead, releaseWrite, writing;
    const read = new Promise(resolve => { releaseRead = resolve; });
    const write = new Promise(resolve => { releaseWrite = resolve; });
    const started = new Promise(resolve => { writing = resolve; });
    const b = client({fetch: async (url, options = {}) => {
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            if (options.method === 'PUT') { writing(); await write; }
            else await read;
        }
        return fetch(url, options);
    }});
    b.markRoundOutcome(2, 'complete');
    releaseRead();
    await started;
    b.markRoundOutcome(3, 'skip');
    releaseWrite();
    assert.equal((await b.ready()).autoStopped, true, 'the startup scheduler must see the opt-out before flush');
    await b.flush();
    assert.equal(store.state.autoStopped, true);
    assert.equal(b.loadState().autoStopped, true);
    assert.equal(store.state.legacyTutorialSettled, true);
    assert.deepEqual(store.state.completedRounds, [2]);
    assert.deepEqual(store.state.skippedRounds, [3]);
});

test('a delayed stop survives a newer ordinary write and preserves its progress', async () => {
    const {client, store, fetch, conflicts} = reminderClients();
    let release, waiting;
    const gate = new Promise(resolve => { release = resolve; });
    const started = new Promise(resolve => { waiting = resolve; });
    const stopping = client({fetch: async (url, options = {}) => {
        if (options.method === 'PUT' && JSON.parse(options.body).state.autoStopped) {
            waiting();
            await gate;
        }
        return fetch(url, options);
    }});
    const other = client();
    await Promise.all([stopping.ready(), other.ready()]);
    const pending = stopReminders(stopping);
    await started;
    other.markRoundOutcome(2, 'complete');
    await other.flush();
    release();
    await pending;
    assert.ok(conflicts() > 0);
    assert.equal(store.state.autoStopped, true);
    assert.deepEqual(store.state.completedRounds, [2]);
});

test('a newer saved local outcome cannot replace the opt-out during startup', async () => {
    const {client, store} = reminderClients({autoStopped: true, legacyTutorialSettled: true});
    const storage = createMemoryStorage({[stateApi.STORAGE_KEY]: JSON.stringify({
        ...store.state, autoStopped: false, legacyTutorialSettled: false,
        completedRounds: [3], updatedAt: '2026-08-01T00:00:00.000Z',
    })});
    const state = await client({storage}).ready();
    assert.equal(state.autoStopped, true);
    assert.equal(store.state.legacyTutorialSettled, true);
    assert.deepEqual(store.state.completedRounds, [3]);
});

test('newer server progress supersedes an offline stop only after a full reset', async () => {
    for (const reset of [false, true]) {
        const {client, store} = reminderClients({
            completedRounds: [3], autoStopped: false,
            resetHistory: reset ? [{day: 'all', source: 'manual', resetAt: '2026-06-30T18:00:00Z'}] : [],
        });
        const storage = createMemoryStorage({[stateApi.STORAGE_KEY]: JSON.stringify({
            version: 3, autoStopped: true, updatedAt: '2026-06-30T00:00:00Z',
        })});
        const state = await client({storage}).ready();
        assert.equal(state.autoStopped, !reset);
        assert.equal(store.state.autoStopped, !reset);
        assert.deepEqual(store.state.completedRounds, [3]);
    }
});

test('only a new full reset enables reminders across clients, without undoing legacy settlement', async () => {
    const {client, store} = reminderClients({autoStopped: true, legacyTutorialSettled: true});
    const a = client(), b = client();
    await Promise.all([a.ready(), b.ready()]);
    a.resetRound(7);
    await a.flush();
    b.requestReplay(9);
    await b.flush();
    assert.equal(store.state.autoStopped, true);
    b.resetAll();
    await b.flush();
    assert.equal(store.state.autoStopped, false);
    a.markRoundOutcome(4, 'skip');
    await a.flush();
    assert.equal(store.state.autoStopped, false);
    assert.equal(store.state.legacyTutorialSettled, true);
    assert.equal(a.getNextAutoRound(a.loadState(), '2099-12-31'), 1);
    const c = client();
    await c.ready();
    await stopReminders(a);
    c.markRoundOutcome(2, 'complete');
    await c.flush();
    assert.equal(store.state.autoStopped, true, 'an already observed reset cannot enable reminders twice');
});

test('twenty offline replays cannot make the same full reset override a later stop', async () => {
    const {client, store} = reminderClients();
    const storage = createMemoryStorage();
    const online = client({storage});
    await online.ready();
    online.resetAll();
    await online.flush();
    const resetMs = Date.parse(store.state.resetHistory[0].resetAt);
    // Only the server still has the original history row. Use the standalone
    // API for the offline mutations, without any server writes.
    const local = client({storage, fetch: undefined});
    await local.ready();
    local.markAutoStartReservation(1, {reservationId:'offline'});
    assert.ok(local.rollbackAutoStartReservation(1, {reservationId:'offline', stopAuto:true}));
    local.markRoundOutcome(2, 'complete');
    for (let i = 0; i < 20; ++i) local.requestReplay(3);
    const offline = local.loadState();
    assert.equal(offline.resetHistory.length, 20);
    assert.ok(offline.resetHistory.every(entry => entry.day === 3));
    assert.equal(store.state.autoStopped, false);
    const reconnected = client({storage});
    const state = await reconnected.ready();
    assert.equal(state.autoStopped, true);
    assert.equal(state.lastFullResetMs, resetMs);
    assert.equal(store.state.autoStopped, true);
    assert.deepEqual(store.state.completedRounds, [2]);
    assert.equal((await client().ready()).autoStopped, true);

    reconnected.resetAll();
    await reconnected.flush();
    assert.equal(store.state.autoStopped, false);
    assert.ok(store.state.lastFullResetMs > resetMs);
});

test('a 409 recognizes a reset omitted from one capped history in both directions', async () => {
    const stamp = '2026-06-29T12:00:00.000Z';
    for (const trimServer of [true, false]) {
        const {client, store, conflicts} = reminderClients({
            resetHistory:[{day:'all', resetAt:stamp, source:'manual'}],
        });
        const a = client(), b = client();
        await Promise.all([a.ready(), b.ready()]);
        await stopReminders(a);
        const replay = trimServer ? a : b;
        for (let i = 0; i < 20; ++i) replay.requestReplay(3);
        await replay.flush();
        if (trimServer) {
            b.markRoundOutcome(2, 'complete');
            await b.flush();
            assert.deepEqual(store.state.completedRounds, [2]);
        }
        assert.ok(conflicts() > 0);
        assert.equal(store.state.autoStopped, true);
        assert.equal(store.state.lastFullResetMs, Date.parse(stamp));
        assert.ok(!store.state.resetHistory.some(entry => entry.day === 'all'));
    }
});

test('a newer full reset survives twenty replays and wins over a later edit to the old schedule', async () => {
    const {client, store} = reminderClients({autoStopped:true, completedRounds:[2]});
    const stale = createMemoryStorage();
    await client({storage:stale}).ready();
    const fresh = client();
    await fresh.ready();
    fresh.resetAll();
    for (let i = 0; i < 20; ++i) fresh.requestReplay(5);
    await fresh.flush();
    const revision = store.revision;
    const local = client({storage:stale, fetch:undefined});
    await local.ready();
    local.markRoundOutcome(4, 'skip');
    const restored = await client({storage:stale}).ready();
    assert.equal(restored.autoStopped, false);
    assert.equal(restored.completedRounds.length + restored.skippedRounds.length, 0);
    assert.ok(restored.lastFullResetMs > 0);
    assert.equal(store.revision, revision, 'stale progress must not be written back');
});

test('a local full reset may override an unseen remote opt-out', async () => {
    const {client, store} = reminderClients();
    const a = client(), b = client();
    await Promise.all([a.ready(), b.ready()]);
    await stopReminders(a);
    b.resetAll({source: 'manual_all_tutorial_reset'});
    await b.flush();
    assert.equal(store.state.autoStopped, false);
    assert.equal(store.state.resetHistory.at(-1).day, 'all');
});

test('revision conflicts preserve settled rounds from concurrent windows', async () => {
    const authoritativeStore = {
        initialized: true,
        revision: 1,
        state: {
            version: 2,
            firstSeenDate: '2026-07-01',
            completedRounds: [],
            skippedRounds: [],
            legacyMigrationCompleted: true,
            updatedAt: '2026-07-01T00:00:00.000Z',
            resetHistory: [],
        },
    };
    const fetch = async (url, options = {}) => {
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            return applyAuthoritativePut(authoritativeStore, options);
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({ ok: true, ...authoritativeStore });
        }
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: 'test-token' });
        }
        return createJsonResponse({}, 404);
    };
    const firstApi = loadBrowserStateApi({ storage: createMemoryStorage(), fetch });
    const secondApi = loadBrowserStateApi({ storage: createMemoryStorage(), fetch });
    await Promise.all([firstApi.ready(), secondApi.ready()]);

    firstApi.markRoundOutcome(1, 'complete');
    await firstApi.flush();
    await new Promise(resolve => setTimeout(resolve, 2));
    secondApi.markRoundOutcome(2, 'skip');
    await secondApi.flush();

    assert.deepEqual(Array.from(authoritativeStore.state.completedRounds), [1]);
    assert.deepEqual(Array.from(authoritativeStore.state.skippedRounds), [2]);
});

test('conflict merging preserves an unseen server reset and unrelated local progress', async () => {
    const authoritativeStore = {
        initialized: true,
        revision: 1,
        state: {
            version: 2,
            firstSeenDate: '2026-07-01',
            completedRounds: [1],
            skippedRounds: [],
            legacyMigrationCompleted: true,
            updatedAt: '2026-07-01T00:00:00.000Z',
            resetHistory: [],
        },
    };
    const fetch = async (url, options = {}) => {
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            return applyAuthoritativePut(authoritativeStore, options);
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({ ok: true, ...authoritativeStore });
        }
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: 'test-token' });
        }
        return createJsonResponse({}, 404);
    };
    const staleApi = loadBrowserStateApi({ storage: createMemoryStorage(), fetch });
    const resetApi = loadBrowserStateApi({ storage: createMemoryStorage(), fetch });
    await Promise.all([staleApi.ready(), resetApi.ready()]);

    resetApi.resetRound(1, { source: 'concurrent-reset' });
    await resetApi.flush();
    await new Promise(resolve => setTimeout(resolve, 2));
    staleApi.markRoundOutcome(2, 'skip');
    await staleApi.flush();

    assert.deepEqual(Array.from(authoritativeStore.state.completedRounds), []);
    assert.deepEqual(Array.from(authoritativeStore.state.skippedRounds), [2]);
    assert.equal(authoritativeStore.state.manualResetRound, 1);
    assert.equal(authoritativeStore.state.resetHistory.at(-1).day, 1);
});

test('flush retries a failed authoritative write and reports permanent failure', async () => {
    const storage = createMemoryStorage();
    let putAttempts = 0;
    let authoritativeState = null;
    const fetch = async (url, options = {}) => {
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            putAttempts += 1;
            if (putAttempts === 1) {
                return createJsonResponse({ ok: false }, 503);
            }
            const body = JSON.parse(options.body);
            authoritativeState = body.state;
            return createJsonResponse({
                ok: true,
                initialized: true,
                revision: 2,
                state: authoritativeState,
            });
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({
                ok: true,
                initialized: true,
                revision: 1,
                state: {
                    version: 2,
                    firstSeenDate: '2026-07-01',
                    completedRounds: [],
                    skippedRounds: [],
                    legacyMigrationCompleted: true,
                },
            });
        }
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: 'test-token' });
        }
        return createJsonResponse({}, 404);
    };
    const browserApi = loadBrowserStateApi({ storage, fetch });
    await browserApi.ready();

    browserApi.markRoundOutcome(1, 'complete');
    await browserApi.flush();

    assert.equal(putAttempts, 2);
    assert.deepEqual(Array.from(authoritativeState.completedRounds), [1]);

    const failingApi = loadBrowserStateApi({
        storage: createMemoryStorage(),
        fetch: async (url, options = {}) => {
            if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
                return createJsonResponse({ ok: false }, 503);
            }
            if (url === stateApi.SERVER_STATE_ENDPOINT) {
                return createJsonResponse({ ok: true, initialized: false, revision: 0, state: null });
            }
            if (url === '/api/config/page_config') {
                return createJsonResponse({ autostart_csrf_token: 'test-token' });
            }
            return createJsonResponse({}, 404);
        },
    });
    await failingApi.ready();
    failingApi.markRoundOutcome(1, 'complete');
    await assert.rejects(failingApi.flush(), /seven-day tutorial state write failed/);
});

test('a delayed stale window cannot overwrite a newer reset', async () => {
    const authoritativeStore = {
        initialized: true,
        revision: 1,
        state: {
            version: 2,
            firstSeenDate: '2026-07-01',
            completedRounds: [],
            skippedRounds: [],
            legacyMigrationCompleted: true,
            updatedAt: '2026-07-01T00:00:00.000Z',
        },
    };
    let releaseDelayedPut;
    let delayedPutStarted = false;
    const delayedGate = new Promise(resolve => {
        releaseDelayedPut = resolve;
    });
    const commonFetch = async (url, options = {}) => {
        if (url === '/api/config/page_config') {
            return createJsonResponse({ autostart_csrf_token: 'test-token' });
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            return applyAuthoritativePut(authoritativeStore, options);
        }
        if (url === stateApi.SERVER_STATE_ENDPOINT) {
            return createJsonResponse({ ok: true, ...authoritativeStore });
        }
        return createJsonResponse({}, 404);
    };
    const delayedFetch = async (url, options = {}) => {
        if (url === stateApi.SERVER_STATE_ENDPOINT && options.method === 'PUT') {
            delayedPutStarted = true;
            await delayedGate;
        }
        return commonFetch(url, options);
    };
    const staleApi = loadBrowserStateApi({ storage: createMemoryStorage(), fetch: delayedFetch });
    const resetApi = loadBrowserStateApi({ storage: createMemoryStorage(), fetch: commonFetch });
    await Promise.all([staleApi.ready(), resetApi.ready()]);

    staleApi.markRoundOutcome(1, 'complete');
    const staleFlush = staleApi.flush();
    while (!delayedPutStarted) {
        await Promise.resolve();
    }
    resetApi.resetRound(1, { source: 'newer-reset' });
    await resetApi.flush();
    releaseDelayedPut();
    await staleFlush;

    assert.deepEqual(Array.from(authoritativeStore.state.completedRounds), []);
    assert.equal(authoritativeStore.state.manualResetRound, 1);
});

test('avatar model boot waits for the seven-day authoritative readiness barrier', () => {
    const indexSource = fs.readFileSync(require.resolve('../../static/js/index.js'), 'utf8');
    const live2dSource = fs.readFileSync(require.resolve('../../static/live2d/live2d-init.js'), 'utf8');

    assert.match(stateSource, /__nekoSevenDayTutorialStateReady\s*=\s*ready\(\)/);
    assert.match(indexSource, /await window\.__nekoSevenDayTutorialStateReady/);
    assert.match(live2dSource, /await window\.__nekoSevenDayTutorialStateReady/);
});
