/* Discover the active appearance provider and load only the host-approved renderer. */
(() => {
  'use strict';
  const endpoint = '/api/appearance/renderer';
  let checking = false;
  let activated = false;

  async function check() {
    if (activated || checking || document.hidden) return;
    checking = true;
    try {
      const response = await fetch(endpoint, {
        credentials: 'same-origin', signal: AbortSignal.timeout(3000)
      });
      if (response.status !== 200 || response.headers.get('X-Neko-Appearance-Version') !== '1') return;
      const stylesheet = document.createElement('link');
      stylesheet.rel = 'stylesheet';
      stylesheet.href = endpoint + '/neko-theme-studio.css';
      const script = document.createElement('script');
      script.src = endpoint + '/neko-theme-studio.js';
      activated = true;
      function onError() {
        stylesheet.remove();
        script.remove();
        activated = false;
      }
      stylesheet.addEventListener('error', onError, {once: true});
      script.addEventListener('error', onError, {once: true});
      script.addEventListener('load', () => {
        clearInterval(timer);
        document.removeEventListener('visibilitychange', check);
      }, {once: true});
      stylesheet.addEventListener('load', () => document.head.append(script), {once: true});
      document.head.append(stylesheet);
    } catch (error) {
      // The native appearance remains available while the provider is unavailable.
    } finally {
      checking = false;
    }
  }

  const timer = setInterval(check, 15000);
  document.addEventListener('visibilitychange', check);
  void check();
})();
