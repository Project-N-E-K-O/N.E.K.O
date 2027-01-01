import type { Payload, WebSocketEnvironment } from './types';

interface LanguagePreference {
    language: string;
    explicitLanguage: string;
    timedOut?: boolean;
    requestFailed?: boolean;
}

export function createConversationSettings(
    env: WebSocketEnvironment, _sendGreetingCheckIfReady: () => void,
) {
    const { window, S, mod } = env;

    let _coreApiCapabilityRefreshPromise: Promise<Payload> | null = null;
    let _coreApiCapabilityRequestGeneration = 0;

    // ========================  ensureWebSocketOpen  ========================

    // 区分"字段未注入"和"字段注入为空串"：未注入返回 null（继续等待 page config 注入），
    // 注入为空串返回 ''（合法的"当前没有角色"，应直接尝试 connect 而不是无谓等待 5s 超时）。
    function getWebSocketCharacterName() {
        var cfg = window.lanlan_config;
        if (!cfg || typeof cfg !== 'object') return null;
        if (!Object.prototype.hasOwnProperty.call(cfg, 'lanlan_name')) return null;
        var v = cfg.lanlan_name;
        return v == null ? '' : String(v);
    }

    function getLiveRendererLanguage() {
        try {
            if (window.i18next && window.i18next.language) return window.i18next.language;
            if (window.i18n && window.i18n.language) return window.i18n.language;
            return localStorage.getItem('i18nextLng') || navigator.language || 'en';
        } catch (_) {
            return 'en';
        }
    }

    function getConversationLanguageForCurrentCharacter() {
        try {
            // Once the server preference has been hydrated, it is authoritative for
            // this session even when a previous localStorage write failed.
            if (S.conversationLanguageHydrated === true) {
                if (S.conversationLanguage) return S.conversationLanguage;
                return getLiveRendererLanguage();
            }
            if (typeof window.getConversationLanguagePreference === 'function') {
                return window.getConversationLanguagePreference(getWebSocketCharacterName() || '');
            }
            if (S.conversationLanguage) return S.conversationLanguage;
            return getLiveRendererLanguage();
        } catch (_) {
            return S.conversationLanguage || 'en';
        }
    }

    function getExplicitConversationLanguageForCurrentCharacter() {
        try {
            if (S.conversationLanguageHydrated === true) {
                return S.conversationLanguageExplicit || '';
            }
            if (typeof window.getExplicitConversationLanguagePreference === 'function') {
                return window.getExplicitConversationLanguagePreference(
                    getWebSocketCharacterName() || ''
                ) || '';
            }
        } catch (_) { /* omit unavailable explicit preference */ }
        return '';
    }

    function hydrateConversationLanguage(characterName: string) {
        var hydrationId = (Number(S._conversationLanguageHydrationId) || 0) + 1;
        S._conversationLanguageHydrationId = hydrationId;
        S.conversationLanguageHydrated = false;
        var fallback = getConversationLanguageForCurrentCharacter();
        if (!characterName) {
            S.conversationLanguage = '';
            S.conversationLanguageExplicit = '';
            S.conversationLanguageHydrated = true;
            return Promise.resolve(fallback);
        }

        var explicitAtStart = '';
        var preferenceRevisionAtStart: number | null = null;
        try {
            if (typeof window.getExplicitConversationLanguagePreference === 'function') {
                explicitAtStart = window.getExplicitConversationLanguagePreference(characterName) || '';
            }
        } catch (_) { /* continue with server hydration */ }
        try {
            if (typeof window.getConversationLanguagePreferenceRevision === 'function') {
                preferenceRevisionAtStart = window.getConversationLanguagePreferenceRevision(characterName);
            }
        } catch (_) { /* retain the value-only fence below */ }

        var request: Promise<LanguagePreference> = fetch('/api/characters/character/' + encodeURIComponent(characterName) + '/language-preference', {
            cache: 'no-store'
        }).then(function (response) {
            if (!response.ok) throw new Error('HTTP ' + response.status);
            return response.json();
        }).then(function (payload) {
            if (!payload || payload.success !== true) throw new Error('invalid language preference response');
            var explicitLanguage = typeof payload.language === 'string'
                ? payload.language.trim()
                : '';
            return {
                language: explicitLanguage,
                explicitLanguage: explicitLanguage
            };
        }).catch(function (error) {
            console.warn('[ConversationLanguage] preference hydration failed, using UI fallback:', error);
            return { language: fallback, explicitLanguage: '', requestFailed: true };
        });

        function applyHydratedConversationLanguage(hydrated: LanguagePreference) {
            var resolved = hydrated || {};
            var degraded = !!(resolved.requestFailed || resolved.timedOut);
            // A successful empty response proves only that there is no durable
            // character preference. Its backend effective_language can lag a
            // URL/localStorage hot switch in this renderer, so resolve the live
            // renderer locale at application time instead of replaying that
            // process-level fallback over a newer UI update.
            var language = resolved.explicitLanguage || (
                degraded
                    ? (resolved.language || fallback)
                    : getLiveRendererLanguage()
            );
            if (S._conversationLanguageHydrationId !== hydrationId) return language;
            var currentExplicit = '';
            var currentExplicitResolved = false;
            var preferenceRevisionChanged = false;
            var localPreferenceOwnsResult = false;
            try {
                if (typeof window.getExplicitConversationLanguagePreference === 'function') {
                    currentExplicit = window.getExplicitConversationLanguagePreference(characterName) || '';
                    currentExplicitResolved = true;
                }
            } catch (_) { /* a newer revision still fences the stale response */ }
            try {
                if (
                    preferenceRevisionAtStart !== null
                    && typeof window.getConversationLanguagePreferenceRevision === 'function'
                ) {
                    preferenceRevisionChanged = (
                        window.getConversationLanguagePreferenceRevision(characterName)
                        !== preferenceRevisionAtStart
                    );
                }
            } catch (_) { /* retain the value-only fence below */ }
            // A revision change covers same-page dispatch:false writes and clears,
            // including those that win before the timeout. Never let a degraded
            // result mark that newer state untrusted or let a late response replace it.
            if (preferenceRevisionChanged) {
                language = currentExplicitResolved && currentExplicit
                    ? currentExplicit
                    : getLiveRendererLanguage();
                resolved = {
                    language: language,
                    explicitLanguage: currentExplicitResolved ? currentExplicit : ''
                };
                degraded = false;
                localPreferenceOwnsResult = true;
            } else if (!degraded && currentExplicit && currentExplicit !== explicitAtStart) {
                // Shared storage can expose a newer explicit value before this
                // document receives its storage event. An unchanged startup cache
                // must not override a fresh authoritative empty response.
                resolved = {
                    language: currentExplicit,
                    explicitLanguage: currentExplicit
                };
                language = currentExplicit;
            }
            var effectiveConversationLanguage = resolved.explicitLanguage || '';
            if (degraded) {
                try {
                    if (typeof window.getCachedConversationLanguagePreference === 'function') {
                        effectiveConversationLanguage = window.getCachedConversationLanguagePreference(
                            characterName
                        ) || '';
                    }
                } catch (_) { effectiveConversationLanguage = ''; }
                try {
                    if (typeof window.markConversationLanguagePreferenceUntrusted === 'function') {
                        window.markConversationLanguagePreferenceUntrusted(characterName);
                    }
                } catch (_) { /* keep hydration fail-soft */ }
            }
            // Fresh hydration stores the durable character preference. A degraded
            // local-cache value may keep this page's templates stable, but it is
            // not server evidence and must remain render-only.
            S.conversationLanguage = effectiveConversationLanguage;
            S.conversationLanguageExplicit = resolved.explicitLanguage || '';
            S.conversationLanguageHydrated = true;
            // Only mirror an explicit character preference into the local cache.
            // effective_language is a UI/global fallback and must remain dynamic.
            if (
                !localPreferenceOwnsResult
                && resolved.explicitLanguage
                && typeof window.setConversationLanguagePreference === 'function'
            ) {
                window.setConversationLanguagePreference(
                    resolved.explicitLanguage,
                    characterName,
                    { dispatch: false, source: 'server' }
                );
            } else if (
                !localPreferenceOwnsResult
                &&
                !resolved.requestFailed
                && !resolved.timedOut
                && typeof window.clearConversationLanguagePreference === 'function'
            ) {
                window.clearConversationLanguagePreference(characterName, {
                    dispatch: false,
                    source: 'server'
                });
            }
            if (!localPreferenceOwnsResult && resolved.explicitLanguage) {
                _syncLanguageToBackend(resolved.explicitLanguage);
            } else if (
                !localPreferenceOwnsResult
                && !resolved.requestFailed
                && !resolved.timedOut
            ) {
                _syncClearedLanguageToBackend(language, characterName);
            }
            _sendGreetingCheckIfReady();
            return language;
        }

        return Promise.race([
            request,
            new Promise<LanguagePreference>(function (resolve) {
                setTimeout(function () {
                    resolve({ language: fallback, explicitLanguage: '', timedOut: true });
                }, 2500);
            })
        ]).then(function (hydrated) {
            var language = applyHydratedConversationLanguage(hydrated);
            if (hydrated && hydrated.timedOut) {
                // The timeout keeps startup responsive, but it must not discard a
                // valid server preference that arrives later for the same character.
                void request.then(function (lateHydrated) {
                    if (lateHydrated && !lateHydrated.requestFailed) {
                        applyHydratedConversationLanguage(lateHydrated);
                    }
                });
            }
            return language;
        });
    }

    // Upper bound for the settings-sync gate below: a hung POST must never
    // block session starts or socket-dependent flows for longer than this.
    var SETTINGS_SYNC_GATE_TIMEOUT_MS = 3000;

    function waitForConversationLanguageHydration() {
        var pending = S._conversationLanguageHydration;
        if (!pending || typeof pending.then !== 'function') return Promise.resolve();
        return pending.catch(function () { /* hydration is fail-soft */ });
    }

    /**
     * Refresh the current Core's independent-ASR capability from the same
     * configuration endpoint used by the API settings UI. The capability is
     * deliberately tri-state: only an explicit false may disable the effective
     * UI. It never rewrites the user's preference or handshake, and a failed or
     * legacy response remains unknown.
     *
     * Concurrent callers in one window share the in-flight refresh. `force`
     * only bypasses completed cache data; the generation fence remains a
     * defensive guard around request publication.
     */
    function publishCoreApiCapability(provider: string, capability: unknown, localAsrAvailable?: unknown, asrSlot?: Payload) {
        var previousProvider = S.coreApiProvider || '';
        var previousCapability = S.coreApiSupportsIndependentAsr;
        var previousLocalAsrAvailable = S.localAsrAvailable;
        var previousAsrSlot = [S.asrSlotActive, S.asrSlotProvider, S.asrSlotAvailability].join('|');
        S.coreApiProvider = typeof provider === 'string' ? provider : '';
        S.coreApiSupportsIndependentAsr =
            typeof capability === 'boolean' ? capability : null;
        S.localAsrAvailable =
            typeof localAsrAvailable === 'boolean' ? localAsrAvailable : null;
        // The speech-recognition slot from API settings. It overrides the Core
        // route and the panel's independent-ASR choices; unknown stays null.
        asrSlot = asrSlot && typeof asrSlot === 'object' ? asrSlot : {};
        S.asrSlotActive = typeof asrSlot.active === 'boolean' ? asrSlot.active : null;
        S.asrSlotProvider = S.asrSlotActive && typeof asrSlot.provider === 'string'
            ? asrSlot.provider
            : '';
        S.asrSlotAvailability = S.asrSlotActive && typeof asrSlot.availability === 'string'
            ? asrSlot.availability
            : '';
        if (
            previousProvider !== S.coreApiProvider
            || previousCapability !== S.coreApiSupportsIndependentAsr
            || previousLocalAsrAvailable !== S.localAsrAvailable
            || previousAsrSlot
                !== [S.asrSlotActive, S.asrSlotProvider, S.asrSlotAvailability].join('|')
        ) {
            try {
                window.dispatchEvent(new CustomEvent(
                    'neko:core-api-capability-changed',
                    {
                        detail: {
                            provider: S.coreApiProvider,
                            supportsIndependentAsr:
                                S.coreApiSupportsIndependentAsr
                        }
                    }
                ));
            } catch (_) { /* optional UI notification */ }
        }
        return {
            provider: S.coreApiProvider,
            supportsIndependentAsr: S.coreApiSupportsIndependentAsr
        };
    }

    function refreshCoreApiCapability(options?: Payload) {
        options = options || {};
        // `force` bypasses completed cache data, not a request that is already
        // in flight. All callers in this window share the same fresh result.
        if (_coreApiCapabilityRefreshPromise) {
            return _coreApiCapabilityRefreshPromise;
        }
        if (
            options.force !== true
            && typeof S.coreApiSupportsIndependentAsr === 'boolean'
        ) {
            return Promise.resolve({
                provider: S.coreApiProvider || '',
                supportsIndependentAsr: S.coreApiSupportsIndependentAsr
            });
        }
        if (typeof window.fetch !== 'function') {
            return Promise.resolve({
                provider: S.coreApiProvider || '',
                supportsIndependentAsr: S.coreApiSupportsIndependentAsr
            });
        }

        var requestGeneration = ++_coreApiCapabilityRequestGeneration;
        var refreshPromise = window.fetch('/api/config/core_api', {
            cache: 'no-store',
            headers: { Accept: 'application/json' }
        }).then(function (response: Response) {
            if (!response || response.ok === false) {
                throw new Error('Core API capability request failed');
            }
            return response.json();
        }).then(function (data: Payload) {
            if (requestGeneration !== _coreApiCapabilityRequestGeneration) {
                return {
                    provider: S.coreApiProvider || '',
                    supportsIndependentAsr: S.coreApiSupportsIndependentAsr
                };
            }
            data = data && typeof data === 'object' ? data : {};
            if (data.success === false) {
                throw new Error('Core API capability response was unsuccessful');
            }
            // Reuse this request for the first text reply, before the settings panel is opened.
            // Keep the local speaker controls independent: calls can still have native audio.
            S.coreApiDisableTts = typeof data.disableTts === 'boolean' ? data.disableTts : null;
            return publishCoreApiCapability(
                typeof data.effectiveCoreApi === 'string'
                    ? data.effectiveCoreApi
                    : data.coreApi,
                data.supportsIndependentAsr,
                data.localAsrAvailable,
                {
                    active: data.asrSlotActive,
                    provider: data.asrSlotProvider,
                    availability: data.asrSlotAvailability
                }
            );
        }).catch(function (error: unknown) {
            console.warn('[Core API] Failed to refresh ASR capability:', error);
            if (requestGeneration === _coreApiCapabilityRequestGeneration) {
                return publishCoreApiCapability('', null);
            }
            return {
                provider: S.coreApiProvider || '',
                supportsIndependentAsr: S.coreApiSupportsIndependentAsr
            };
        }).finally(function () {
            if (_coreApiCapabilityRefreshPromise === refreshPromise) {
                _coreApiCapabilityRefreshPromise = null;
            }
        });
        _coreApiCapabilityRefreshPromise = refreshPromise;
        return refreshPromise;
    }

    // Prime the capability once for both Web and Electron windows. API Core
    // changes normally reload these pages; the microphone popup also forces a
    // refresh so a window that missed that reload cannot keep a stale view.
    refreshCoreApiCapability();

    function syncProactiveVisionConsent(enabled?: boolean) {
        if (typeof enabled !== 'boolean') {
            // Same rule as a settings save (appSettings.visionConsentForBackend):
            // this window's value, unless another window's revocation has not
            // reached it yet. An unknown local value still sends nothing.
            enabled = S.proactiveVisionEnabled;
            if (typeof enabled === 'boolean' && window.appSettings
                && typeof window.appSettings.visionConsentForBackend === 'function') {
                enabled = window.appSettings.visionConsentForBackend();
            }
        }
        if (typeof enabled !== 'boolean' || !S.socket || S.socket.readyState !== WebSocket.OPEN) return;
        try {
            S.socket.send(JSON.stringify({ action: 'proactive_vision_consent', enabled: enabled }));
        } catch (error) {
            console.warn('[App] proactive vision consent sync failed:', error);
        }
    }
    mod.syncProactiveVisionConsent = syncProactiveVisionConsent;

    // Only the dedicated conversation-language event updates the explicit
    // template-language preference. UI locale changes still refresh the
    // render-only fallback used by sessions without an explicit preference.
    function _syncLanguageToBackend(lng: string) {
        if (!lng || typeof lng !== 'string') return;
        S._conversationLanguageClearPending = null;
        if (!S.socket || S.socket.readyState !== WebSocket.OPEN) return;
        try {
            S.socket.send(JSON.stringify({
                action: 'language_update',
                language: lng,
            }));
        } catch (e) {
            console.warn('[language_update] send failed:', e);
        }
    }
    function _syncRenderLanguageToBackend(lng: string) {
        if (!lng || typeof lng !== 'string') return;
        if (!S.socket || S.socket.readyState !== WebSocket.OPEN) return;
        try {
            S.socket.send(JSON.stringify({
                action: 'language_update',
                render_language: lng,
            }));
        } catch (e) {
            console.warn('[language_update] render language send failed:', e);
        }
    }
    function _syncClearedLanguageToBackend(lng: string, characterName: string) {
        if (!lng || typeof lng !== 'string') return;
        var currentName = getWebSocketCharacterName() || '';
        var targetName = characterName || currentName;
        if (!targetName || targetName !== currentName) return;
        S._conversationLanguageClearPending = {
            characterName: targetName
        };
        if (!S.socket || S.socket.readyState !== WebSocket.OPEN) return;
        try {
            S.socket.send(JSON.stringify({
                action: 'language_update',
                clear_language_preference: true,
                render_language: lng,
            }));
            S._conversationLanguageClearPending = null;
        } catch (e) {
            console.warn('[language_update] clear language send failed:', e);
        }
    }
    function _applyClearedConversationLanguage(characterName: string) {
        var currentName = getWebSocketCharacterName() || '';
        if (!characterName || characterName !== currentName) return;
        S._conversationLanguageHydrationId =
            (Number(S._conversationLanguageHydrationId) || 0) + 1;
        S.conversationLanguage = '';
        S.conversationLanguageExplicit = '';
        S.conversationLanguageHydrated = true;
        _syncClearedLanguageToBackend(
            getConversationLanguageForCurrentCharacter(),
            characterName
        );
        _sendGreetingCheckIfReady();
    }
    if (window.i18next && typeof window.i18next.on === 'function') {
        window.i18next.on('languageChanged', _syncRenderLanguageToBackend);
    } else {
        window.addEventListener('localechange', function () {
            try {
                var lng = (window.i18next && typeof window.i18next.language === 'string')
                    ? window.i18next.language : '';
                _syncRenderLanguageToBackend(lng);
            } catch (_) { /* noop */ }
        });
    }
    window.addEventListener('neko:conversation-language-changed', function (event: CustomEvent) {
        var detail = event && event.detail ? event.detail : {};
        var currentName = getWebSocketCharacterName() || '';
        if (!detail.character_name || detail.character_name !== currentName) return;
        if (!detail.language || typeof detail.language !== 'string') return;
        S._conversationLanguageHydrationId =
            (Number(S._conversationLanguageHydrationId) || 0) + 1;
        S.conversationLanguage = detail.language;
        S.conversationLanguageExplicit = detail.language;
        S.conversationLanguageHydrated = true;
        _syncLanguageToBackend(detail.language);
        _sendGreetingCheckIfReady();
    });
    window.addEventListener('neko:conversation-language-cleared', function (event: CustomEvent) {
        var detail = event && event.detail ? event.detail : {};
        _applyClearedConversationLanguage(detail.character_name || '');
    });
    window.addEventListener('storage', function (event: StorageEvent) {
        var currentName = getWebSocketCharacterName() || '';
        var expectedKey = currentName
            ? 'nekoConversationLanguage:' + encodeURIComponent(currentName)
            : '';
        var expectedUntrustedKey = currentName
            ? 'nekoConversationLanguageUntrusted:' + encodeURIComponent(currentName)
            : '';
        if (expectedUntrustedKey && event.key === expectedUntrustedKey) {
            if (event.newValue === '1') {
                // A failed hydration in another window is weaker evidence than
                // this window's in-flight or already confirmed server result.
                // Let an active GET settle, and re-publish a confirmed explicit
                // value so the sibling marker converges back to trusted state.
                if (S.conversationLanguageHydrated !== true) return;
                if (S.conversationLanguageExplicit) {
                    if (typeof window.setConversationLanguagePreference === 'function') {
                        window.setConversationLanguagePreference(
                            S.conversationLanguageExplicit,
                            currentName,
                            { dispatch: false, source: 'server' }
                        );
                    }
                    return;
                }
                try {
                    if (typeof window.getCachedConversationLanguagePreference === 'function') {
                        S.conversationLanguage = window.getCachedConversationLanguagePreference(
                            currentName
                        ) || '';
                    }
                } catch (_) { S.conversationLanguage = ''; }
                S.conversationLanguageExplicit = '';
                S.conversationLanguageHydrated = true;
                _syncRenderLanguageToBackend(getConversationLanguageForCurrentCharacter());
                _sendGreetingCheckIfReady();
                return;
            }
            // Marker removal must not cancel stronger in-flight/server evidence.
            // A successful sibling write leaves a trusted explicit cache that can
            // be applied directly; only a true clear/no-evidence state needs GET.
            if (S.conversationLanguageHydrated !== true) return;
            if (S.conversationLanguageExplicit) return;
            var trustedExplicitLanguage = '';
            try {
                if (typeof window.getExplicitConversationLanguagePreference === 'function') {
                    trustedExplicitLanguage = window.getExplicitConversationLanguagePreference(
                        currentName
                    ) || '';
                }
            } catch (_) { trustedExplicitLanguage = ''; }
            if (trustedExplicitLanguage) {
                S.conversationLanguage = trustedExplicitLanguage;
                S.conversationLanguageExplicit = trustedExplicitLanguage;
                S.conversationLanguageHydrated = true;
                _syncLanguageToBackend(trustedExplicitLanguage);
                _sendGreetingCheckIfReady();
                return;
            }
            S._conversationLanguageHydration = hydrateConversationLanguage(currentName);
            return;
        }
        if (!expectedKey || event.key !== expectedKey) return;
        if (!event.newValue) {
            if (typeof window.clearConversationLanguagePreference === 'function') {
                window.clearConversationLanguagePreference(currentName, {
                    dispatch: false,
                    source: 'storage'
                });
            }
            _applyClearedConversationLanguage(currentName);
            return;
        }
        S._conversationLanguageHydrationId =
            (Number(S._conversationLanguageHydrationId) || 0) + 1;
        S.conversationLanguage = event.newValue;
        S.conversationLanguageExplicit = event.newValue;
        S.conversationLanguageHydrated = true;
        _syncLanguageToBackend(event.newValue);
        _sendGreetingCheckIfReady();
    });

    return {
        getWebSocketCharacterName, SETTINGS_SYNC_GATE_TIMEOUT_MS, waitForConversationLanguageHydration,
        refreshCoreApiCapability, getExplicitConversationLanguageForCurrentCharacter,
        getConversationLanguageForCurrentCharacter, hydrateConversationLanguage,
        syncProactiveVisionConsent, _syncClearedLanguageToBackend, _syncRenderLanguageToBackend,
    };
}
