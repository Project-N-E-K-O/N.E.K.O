/**
 * 往本机接口写东西：带上页面共用的令牌（接口只认自己页面发来的写请求）。
 * 令牌过期（后端重启过）就重取一次再发，不反复重试；其余失败原样交给调用方。
 */
(function () {
    'use strict';

    let token = '';

    async function tokenHeaders(refresh, signal) {
        if (refresh) token = '';
        if (!token) {
            try {
                const response = await fetch('/api/config/mutation_token', { cache: 'no-store', signal });
                const config = response.ok ? await response.json() : null;
                if (config && typeof config.autostart_csrf_token === 'string') token = config.autostart_csrf_token;
            } catch (error) {
                if (signal?.aborted) throw error;      // 调用方已经放弃了，不再往下发
                /* 没取到也照发，接口会说明为什么不收 */
            }
        }
        return token ? { 'X-CSRF-Token': token } : {};
    }

    async function tokenRejected(response) {
        if (response.status !== 403) return false;
        try { return (await response.clone().json()).error_code === 'csrf_validation_failed'; } catch (_) { return false; }
    }

    window.localMutationFetch = async function localMutationFetch(url, options = {}) {
        const send = async refresh => fetch(url, {
            ...options, headers: { ...options.headers, ...await tokenHeaders(refresh, options.signal) }
        });
        const response = await send(false);
        return await tokenRejected(response) ? send(true) : response;
    };
})();
