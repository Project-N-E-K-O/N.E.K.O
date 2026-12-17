(function (global) {
  'use strict';

  var cachedToken = '';
  var tokenEpoch = 0;
  var inflightTokenPromise = null;
  var inflightRefreshPromise = null;

  function resolveTokenUrl() {
    var loc = global.location;
    if (loc && typeof loc.origin === 'string' && loc.origin && loc.origin !== 'null') {
      try {
        return new URL('/security/csrf-token', loc.origin).href;
      } catch (_err) {
        return '/security/csrf-token';
      }
    }
    return '/security/csrf-token';
  }

  function resolveRequestTarget(input) {
    var isRequestObj = typeof Request !== 'undefined' && input instanceof Request;
    var rawUrl = '';
    if (isRequestObj) {
      rawUrl = input.url;
    } else if (typeof URL !== 'undefined' && input instanceof URL) {
      rawUrl = input.href;
    } else if (typeof input === 'string') {
      rawUrl = input;
    } else if (input && typeof input.toString === 'function') {
      rawUrl = input.toString();
    }

    var loc = global.location;
    if (!loc || typeof loc.origin !== 'string' || !loc.origin || loc.origin === 'null') {
      return {
        sameOrigin: Boolean(rawUrl && rawUrl.charAt(0) === '/' && rawUrl.charAt(1) !== '/'),
        url: rawUrl,
        isRequest: isRequestObj,
      };
    }

    var doc = global.document;
    var baseHref = (doc && typeof doc.baseURI === 'string' && doc.baseURI)
      ? doc.baseURI
      : (typeof loc.href === 'string' ? loc.href : loc.origin);
    try {
      var resolved = isRequestObj ? new URL(rawUrl) : new URL(rawUrl, baseHref);
      return {
        sameOrigin: resolved.origin === loc.origin,
        url: resolved.href,
        isRequest: isRequestObj,
      };
    } catch (_err) {
      return {
        sameOrigin: false,
        url: rawUrl,
        isRequest: isRequestObj,
      };
    }
  }

  function requestTokenFromHost(requestEpoch) {
    return global.fetch(resolveTokenUrl(), {
      method: 'GET',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    }).then(async function (res) {
      if (!res.ok) {
        throw new Error('Failed to fetch CSRF token: HTTP ' + res.status);
      }
      var data = await res.json();
      var token = (data && typeof data.csrf_token === 'string') ? data.csrf_token : '';
      if (requestEpoch === tokenEpoch) {
        cachedToken = token;
        return token;
      }
      return cachedToken || token;
    });
  }

  async function fetchCsrfToken(forceRefresh, staleToken) {
    if (!forceRefresh) {
      if (cachedToken) {
        return cachedToken;
      }
      if (inflightTokenPromise) {
        return inflightTokenPromise;
      }
      var initialEpoch = tokenEpoch;
      var initialPromise = requestTokenFromHost(initialEpoch).finally(function () {
        if (inflightTokenPromise === initialPromise) {
          inflightTokenPromise = null;
        }
      });
      inflightTokenPromise = initialPromise;
      return initialPromise;
    }

    if (cachedToken && typeof staleToken === 'string' && staleToken && cachedToken !== staleToken) {
      return cachedToken;
    }
    if (inflightRefreshPromise) {
      return inflightRefreshPromise;
    }
    tokenEpoch += 1;
    var refreshEpoch = tokenEpoch;
    var refreshPromise = requestTokenFromHost(refreshEpoch).finally(function () {
      if (inflightRefreshPromise === refreshPromise) {
        inflightRefreshPromise = null;
      }
      inflightTokenPromise = null;
    });
    inflightRefreshPromise = refreshPromise;
    return refreshPromise;
  }

  function isSafeMethod(method) {
    var upper = String(method || 'GET').toUpperCase();
    return upper === 'GET' || upper === 'HEAD' || upper === 'OPTIONS';
  }

  function isHostTokenRetryResponse(response) {
    return Boolean(
      response &&
      response.status === 403 &&
      response.headers &&
      response.headers.get('X-CSRF-Failure') === 'token'
    );
  }

  function hasReadableStreamBody(body) {
    return typeof ReadableStream !== 'undefined' && body instanceof ReadableStream;
  }

  async function serviceFetch(input, init) {
    var options = Object.assign({}, init || {});
    var target = resolveRequestTarget(input);
    var fetchTarget = target.isRequest ? input : target.url;
    var method = options.method || (target.isRequest ? input.method : 'GET');
    if (isSafeMethod(method) || !target.sameOrigin) {
      return global.fetch(fetchTarget, options);
    }

    var retryable = !hasReadableStreamBody(options.body);
    var retryRequest = null;
    if (retryable && target.isRequest) {
      try {
        retryRequest = input.clone();
      } catch (_err) {
        retryable = false;
      }
    }

    var callerSpecifiedMode = Boolean(
      (init && init.mode) ||
      (target.isRequest && input.mode && input.mode !== 'cors')
    );
    var defaultSameOriginMode = !callerSpecifiedMode && (!options.redirect || options.redirect === 'follow');

    var token = await fetchCsrfToken(false);
    var headers = new Headers(options.headers || (target.isRequest ? input.headers : undefined));
    if (token) {
      // Design decision:
      // 1. When the caller did not specify `mode` (and did not opt into `manual` /
      //    `error` redirect handling), default `options.mode = 'same-origin'` so a
      //    307/308 open redirect cannot forward `X-CSRF-Token` to an external origin
      //    that approves the target-answered CORS preflight.
      // 2. When the caller explicitly provides `mode` (e.g. `mode: 'cors'`) or
      //    `redirect: 'manual'` (e.g. inspecting external OAuth redirects documented
      //    in plugin-service-proxy.md §6.1), preserve the caller's RequestInit as-is.
      headers.set('X-CSRF-Token', token);
      if (defaultSameOriginMode) {
        options.mode = 'same-origin';
      }
    }
    options.headers = headers;

    var response = await global.fetch(fetchTarget, options);
    if (!retryable) {
      return response;
    }
    if (isHostTokenRetryResponse(response)) {
      var refreshed = await fetchCsrfToken(true, token);
      var retryHeaders = new Headers(options.headers);
      var retryOptions = Object.assign({}, options, { headers: retryHeaders });
      if (refreshed) {
        retryHeaders.set('X-CSRF-Token', refreshed);
        if (defaultSameOriginMode) {
          retryOptions.mode = 'same-origin';
        }
      } else {
        retryHeaders.delete('X-CSRF-Token');
      }
      return global.fetch(retryRequest || fetchTarget, retryOptions);
    }
    return response;
  }

  global.NekoPluginService = {
    getCsrfToken: function (opts) {
      return fetchCsrfToken(Boolean(opts && opts.forceRefresh));
    },
    fetch: serviceFetch,
  };
})(typeof window !== 'undefined' ? window : globalThis);
