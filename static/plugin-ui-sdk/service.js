(function (global) {
  'use strict';

  var cachedToken = '';
  var inflightTokenPromise = null;
  var inflightRefreshPromise = null;

  function resolveTokenUrl() {
    return '/security/csrf-token';
  }

  function isSameOriginRequest(input) {
    var rawUrl = '';
    if (typeof Request !== 'undefined' && input instanceof Request) {
      rawUrl = input.url;
    } else if (typeof input === 'string') {
      rawUrl = input;
    } else if (input && typeof input.toString === 'function') {
      rawUrl = input.toString();
    }
    var loc = global.location;
    if (!loc || typeof loc.origin !== 'string' || !loc.origin || loc.origin === 'null') {
      return Boolean(rawUrl && rawUrl.charAt(0) === '/' && rawUrl.charAt(1) !== '/');
    }
    try {
      return new URL(rawUrl, loc.href).origin === loc.origin;
    } catch (_err) {
      return false;
    }
  }

  function requestTokenFromHost() {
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
      cachedToken = token;
      return token;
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
      var initialPromise = requestTokenFromHost().finally(function () {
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
    var refreshPromise = requestTokenFromHost().finally(function () {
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

  function isJsonResponse(response) {
    var contentType = response && response.headers && response.headers.get
      ? String(response.headers.get('content-type') || '').toLowerCase()
      : '';
    return contentType.indexOf('application/json') !== -1 || contentType.indexOf('+json') !== -1;
  }

  async function shouldRetryCsrfToken(response) {
    if (!response || response.status !== 403) {
      return false;
    }
    var failureHeader = response.headers && response.headers.get('X-CSRF-Failure');
    if (failureHeader === 'token') {
      return true;
    }
    if (failureHeader) {
      return false;
    }
    if (!isJsonResponse(response)) {
      return false;
    }
    try {
      var payload = await response.clone().json();
      var detailObj = (payload && payload.detail && typeof payload.detail === 'object') ? payload.detail : payload;
      return Boolean(
        detailObj &&
        detailObj.error_code === 'csrf_validation_failed' &&
        detailObj.csrf_failure === 'token'
      );
    } catch (_err) {
      return false;
    }
  }

  function hasReadableStreamBody(body) {
    return typeof ReadableStream !== 'undefined' && body instanceof ReadableStream;
  }

  async function serviceFetch(input, init) {
    var options = Object.assign({}, init || {});
    var isRequestObj = typeof Request !== 'undefined' && input instanceof Request;
    var method = options.method || (isRequestObj ? input.method : 'GET');
    if (isSafeMethod(method) || !isSameOriginRequest(input)) {
      return global.fetch(input, options);
    }

    var retryable = !hasReadableStreamBody(options.body);
    var retryRequest = null;
    if (retryable && isRequestObj) {
      try {
        retryRequest = input.clone();
      } catch (_err) {
        retryable = false;
      }
    }

    var token = await fetchCsrfToken(false);
    var headers = new Headers(options.headers || (isRequestObj ? input.headers : undefined));
    if (token) {
      headers.set('X-CSRF-Token', token);
    }
    options.headers = headers;

    var response = await global.fetch(input, options);
    if (!retryable) {
      return response;
    }
    if (await shouldRetryCsrfToken(response)) {
      var refreshed = await fetchCsrfToken(true, token);
      var retryHeaders = new Headers(options.headers);
      if (refreshed) {
        retryHeaders.set('X-CSRF-Token', refreshed);
      } else {
        retryHeaders.delete('X-CSRF-Token');
      }
      var retryOptions = Object.assign({}, options, { headers: retryHeaders });
      return global.fetch(retryRequest || input, retryOptions);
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
