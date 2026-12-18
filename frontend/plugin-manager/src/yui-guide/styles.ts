import type { DashboardGuideHost } from './host'

export const ROOT_ID = 'yui-guide-plugin-dashboard-runtime'

export function injectStyle(assets: DashboardGuideHost['assets']) {
  const { leftCatEarUrl, rightCatEarUrl, catPawUrl, defaultGhostCursorUrl, clickGhostCursorUrl } = assets
  if (document.getElementById(`${ROOT_ID}-style`)) {
    return
  }

  const style = document.createElement('style')
  style.id = `${ROOT_ID}-style`
  style.textContent = `
    #${ROOT_ID},
    #${ROOT_ID} .yui-guide-plugin-backdrop,
    #${ROOT_ID} .yui-guide-plugin-backdrop *,
    #${ROOT_ID} .yui-guide-plugin-interaction-shield,
    #${ROOT_ID} .yui-guide-plugin-spotlight,
    html.yui-guide-plugin-dashboard-running [data-yui-cursor-hidden="true"],
    body.yui-guide-plugin-dashboard-running [data-yui-cursor-hidden="true"],
    html.yui-taking-over [data-yui-cursor-hidden="true"],
    body.yui-taking-over [data-yui-cursor-hidden="true"] {
      cursor: auto !important;
    }

    html.yui-guide-plugin-dashboard-running button,
    html.yui-guide-plugin-dashboard-running a[href],
    html.yui-guide-plugin-dashboard-running input,
    html.yui-guide-plugin-dashboard-running select,
    html.yui-guide-plugin-dashboard-running textarea,
    html.yui-guide-plugin-dashboard-running summary,
    html.yui-guide-plugin-dashboard-running [role="button"],
    html.yui-guide-plugin-dashboard-running [role="link"],
    html.yui-guide-plugin-dashboard-running [tabindex]:not([tabindex="-1"]),
    body.yui-guide-plugin-dashboard-running button,
    body.yui-guide-plugin-dashboard-running a[href],
    body.yui-guide-plugin-dashboard-running input,
    body.yui-guide-plugin-dashboard-running select,
    body.yui-guide-plugin-dashboard-running textarea,
    body.yui-guide-plugin-dashboard-running summary,
    body.yui-guide-plugin-dashboard-running [role="button"],
    body.yui-guide-plugin-dashboard-running [role="link"],
    body.yui-guide-plugin-dashboard-running [tabindex]:not([tabindex="-1"]) {
      cursor: auto !important;
    }

    /* Double .yui-taking-over to out-specificity earlier cursor:auto !important rules. */
    html.yui-taking-over.yui-taking-over,
    html.yui-taking-over.yui-taking-over *,
    body.yui-taking-over.yui-taking-over,
    body.yui-taking-over.yui-taking-over *,
    html.yui-taking-over [data-yui-cursor-hidden="true"],
    body.yui-taking-over [data-yui-cursor-hidden="true"],
    html.yui-guide-plugin-dashboard-running.yui-taking-over button,
    html.yui-guide-plugin-dashboard-running.yui-taking-over a[href],
    html.yui-guide-plugin-dashboard-running.yui-taking-over input,
    html.yui-guide-plugin-dashboard-running.yui-taking-over select,
    html.yui-guide-plugin-dashboard-running.yui-taking-over textarea,
    html.yui-guide-plugin-dashboard-running.yui-taking-over summary,
    html.yui-guide-plugin-dashboard-running.yui-taking-over [role="button"],
    html.yui-guide-plugin-dashboard-running.yui-taking-over [role="link"],
    html.yui-guide-plugin-dashboard-running.yui-taking-over [tabindex]:not([tabindex="-1"]),
    body.yui-guide-plugin-dashboard-running.yui-taking-over button,
    body.yui-guide-plugin-dashboard-running.yui-taking-over a[href],
    body.yui-guide-plugin-dashboard-running.yui-taking-over input,
    body.yui-guide-plugin-dashboard-running.yui-taking-over select,
    body.yui-guide-plugin-dashboard-running.yui-taking-over textarea,
    body.yui-guide-plugin-dashboard-running.yui-taking-over summary,
    body.yui-guide-plugin-dashboard-running.yui-taking-over [role="button"],
    body.yui-guide-plugin-dashboard-running.yui-taking-over [role="link"],
    body.yui-guide-plugin-dashboard-running.yui-taking-over [tabindex]:not([tabindex="-1"]) {
      cursor: none !important;
    }

    html.yui-guide-plugin-dashboard-running.yui-taking-over.yui-user-cursor-revealed,
    html.yui-guide-plugin-dashboard-running.yui-taking-over.yui-user-cursor-revealed *,
    html.yui-guide-plugin-dashboard-running.yui-taking-over.yui-resistance-cursor-reveal,
    html.yui-guide-plugin-dashboard-running.yui-taking-over.yui-resistance-cursor-reveal *,
    body.yui-guide-plugin-dashboard-running.yui-taking-over.yui-user-cursor-revealed,
    body.yui-guide-plugin-dashboard-running.yui-taking-over.yui-user-cursor-revealed *,
    body.yui-guide-plugin-dashboard-running.yui-taking-over.yui-resistance-cursor-reveal,
    body.yui-guide-plugin-dashboard-running.yui-taking-over.yui-resistance-cursor-reveal * {
      cursor: auto !important;
    }

    #${ROOT_ID} {
      position: fixed;
      inset: 0;
      pointer-events: none;
      z-index: 2147483646;
    }

    #${ROOT_ID} .yui-guide-plugin-control-banner {
      position: fixed;
      top: max(14px, env(safe-area-inset-top));
      left: 50%;
      z-index: 42;
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      max-width: min(520px, calc(100vw - 180px));
      min-height: 34px;
      box-sizing: border-box;
      padding: 7px 14px;
      border: 1px solid rgba(255, 255, 255, 0.18);
      border-radius: 8px;
      background: rgba(19, 28, 40, 0.9);
      box-shadow:
        0 12px 32px rgba(12, 18, 26, 0.22),
        inset 0 1px 0 rgba(255, 255, 255, 0.08);
      color: #fff8ef;
      font-size: 13px;
      font-weight: 700;
      line-height: 1.3;
      text-align: center;
      overflow-wrap: anywhere;
      pointer-events: none;
      opacity: 0;
      transform: translate(-50%, -6px);
      --yui-guide-plugin-control-banner-emphasis-ease: cubic-bezier(0.16, 1, 0.3, 1);
      transition:
        opacity 180ms ease,
        top 420ms var(--yui-guide-plugin-control-banner-emphasis-ease),
        max-width 420ms var(--yui-guide-plugin-control-banner-emphasis-ease),
        padding 420ms var(--yui-guide-plugin-control-banner-emphasis-ease),
        font-size 420ms var(--yui-guide-plugin-control-banner-emphasis-ease),
        transform 420ms var(--yui-guide-plugin-control-banner-emphasis-ease);
      backdrop-filter: blur(10px) saturate(1.08);
    }

    #${ROOT_ID} .yui-guide-plugin-control-banner.is-visible {
      opacity: 1;
      transform: translate(-50%, 0);
    }

    #${ROOT_ID} .yui-guide-plugin-control-banner.is-interrupt-emphasis {
      top: 50%;
      max-width: min(720px, calc(100vw - 40px));
      padding: 16px 26px;
      font-size: 17px;
      transform: translate(-50%, -50%) scale(3);
    }

    #${ROOT_ID} .yui-guide-plugin-control-banner[hidden] {
      display: none !important;
    }

    #${ROOT_ID} .yui-guide-plugin-control-banner::before {
      content: '';
      width: 8px;
      height: 8px;
      flex: 0 0 auto;
      border-radius: 999px;
      background: #38d6bb;
      box-shadow: 0 0 0 4px rgba(56, 214, 187, 0.18);
    }

    #${ROOT_ID} .yui-guide-plugin-backdrop {
      position: fixed;
      inset: 0;
      width: 100%;
      height: 100%;
      display: none !important;
      opacity: 0 !important;
      visibility: hidden !important;
      transition: none !important;
    }

    #${ROOT_ID} .yui-guide-plugin-interaction-shield {
      position: fixed;
      inset: 0;
      pointer-events: auto;
      background: transparent;
      touch-action: none;
      user-select: none;
      -webkit-user-select: none;
    }

    #${ROOT_ID} .yui-guide-plugin-backdrop-cutout {
      transition:
        x 220ms ease,
        y 220ms ease,
        width 220ms ease,
        height 220ms ease,
        rx 220ms ease,
        ry 220ms ease;
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight {
      position: fixed;
      border-radius: 18px;
      opacity: 0;
      overflow: visible;
      isolation: isolate;
      transition:
        opacity 180ms ease,
        left 220ms ease,
        top 220ms ease,
        width 220ms ease,
        height 220ms ease;
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight-chrome {
      position: absolute;
      inset: 3px;
      border-radius: inherit;
      overflow: hidden;
      isolation: isolate;
      background: linear-gradient(180deg, rgba(84, 133, 255, 0.09), rgba(89, 211, 255, 0.03));
      box-shadow:
        0 0 0 1px rgba(214, 243, 255, 0.72),
        0 0 18px rgba(104, 194, 255, 0.56),
        0 0 34px rgba(87, 136, 255, 0.26),
        inset 0 0 16px rgba(131, 214, 255, 0.16);
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight-sweep {
      position: absolute;
      inset: 8px;
      border-radius: inherit;
      overflow: hidden;
      pointer-events: none;
      z-index: 4;
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight-sweep::before {
      content: '';
      position: absolute;
      top: -22%;
      bottom: -22%;
      left: -48%;
      width: 34%;
      background:
        linear-gradient(108deg, transparent 0 10%, rgba(255, 255, 255, 0.58) 45%, rgba(125, 225, 255, 0.26) 58%, transparent 100%);
      filter: blur(0.2px);
      opacity: 0;
      transform: translateX(0) skewX(-12deg);
      animation: yui-guide-plugin-spotlight-sheen 2.4s ease-in-out infinite;
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight-chrome::before {
      content: '';
      position: absolute;
      inset: 0;
      padding: 2px;
      border-radius: inherit;
      --yui-guide-plugin-spotlight-corner-size: min(34%, 138px);
      --yui-guide-plugin-spotlight-border-gap: min(68%, 144px);
      background:
        linear-gradient(rgba(39, 89, 228, 0.98), rgba(39, 89, 228, 0.98)) top center / calc(100% - var(--yui-guide-plugin-spotlight-border-gap)) 2px no-repeat,
        linear-gradient(rgba(39, 89, 228, 0.98), rgba(39, 89, 228, 0.98)) bottom center / calc(100% - var(--yui-guide-plugin-spotlight-border-gap)) 2px no-repeat,
        linear-gradient(90deg, rgba(39, 89, 228, 0.98), rgba(39, 89, 228, 0.98)) left center / 2px calc(100% - var(--yui-guide-plugin-spotlight-border-gap)) no-repeat,
        linear-gradient(90deg, rgba(39, 89, 228, 0.98), rgba(39, 89, 228, 0.98)) right center / 2px calc(100% - var(--yui-guide-plugin-spotlight-border-gap)) no-repeat,
        radial-gradient(circle at top left,
          rgba(235, 249, 255, 0.98) 0,
          rgba(186, 231, 255, 0.98) 13%,
          rgba(76, 137, 255, 0.95) 52%,
          rgba(39, 89, 228, 0.98) 96%,
          transparent 100%
        ) top left / var(--yui-guide-plugin-spotlight-corner-size) var(--yui-guide-plugin-spotlight-corner-size) no-repeat,
        radial-gradient(circle at top right,
          rgba(235, 249, 255, 0.98) 0,
          rgba(186, 231, 255, 0.98) 13%,
          rgba(76, 137, 255, 0.95) 52%,
          rgba(39, 89, 228, 0.98) 96%,
          transparent 100%
        ) top right / var(--yui-guide-plugin-spotlight-corner-size) var(--yui-guide-plugin-spotlight-corner-size) no-repeat,
        radial-gradient(circle at bottom right,
          rgba(235, 249, 255, 0.98) 0,
          rgba(186, 231, 255, 0.98) 13%,
          rgba(76, 137, 255, 0.95) 52%,
          rgba(39, 89, 228, 0.98) 96%,
          transparent 100%
        ) bottom right / var(--yui-guide-plugin-spotlight-corner-size) var(--yui-guide-plugin-spotlight-corner-size) no-repeat,
        radial-gradient(circle at bottom left,
          rgba(235, 249, 255, 0.98) 0,
          rgba(186, 231, 255, 0.98) 13%,
          rgba(76, 137, 255, 0.95) 52%,
          rgba(39, 89, 228, 0.98) 96%,
          transparent 100%
        ) bottom left / var(--yui-guide-plugin-spotlight-corner-size) var(--yui-guide-plugin-spotlight-corner-size) no-repeat;
      pointer-events: none;
      z-index: 2;
      -webkit-mask:
        linear-gradient(#000 0 0) content-box,
        linear-gradient(#000 0 0);
      -webkit-mask-composite: xor;
      mask:
        linear-gradient(#000 0 0) content-box,
        linear-gradient(#000 0 0);
      mask-composite: exclude;
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight-decoration {
      position: absolute;
      pointer-events: none;
      background-position: center;
      background-repeat: no-repeat;
      background-size: contain;
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight-ear-left {
      top: -29px;
      left: 2px;
      width: 94.5px;
      height: 40.5px;
      background-image: url('${leftCatEarUrl}');
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight-ear-right {
      top: -30px;
      right: 2px;
      width: 94.5px;
      height: 40.5px;
      background-image: url('${rightCatEarUrl}');
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight-paw {
      right: -18px;
      bottom: -11px;
      width: 51px;
      height: 51px;
      background-image: url('${catPawUrl}');
      filter: drop-shadow(0 0 8px rgba(119, 211, 255, 0.58));
    }

    #${ROOT_ID} .yui-guide-plugin-spotlight.is-visible {
      opacity: 1;
      animation: yui-guide-plugin-pulse 1.5s ease-in-out infinite;
    }

    #${ROOT_ID} .yui-guide-plugin-pointer {
      position: fixed;
      left: 0;
      top: 0;
      width: 46px;
      height: 46px;
      opacity: 0;
      pointer-events: none;
      z-index: 2147483647;
      transform: translate3d(-9999px, -9999px, 0);
      transform-origin: center center;
      transition:
        transform var(--yui-guide-plugin-pointer-duration, 0ms) cubic-bezier(0.22, 1, 0.36, 1),
        opacity 120ms ease,
        scale 120ms ease;
      will-change: transform;
      background-image: url('${defaultGhostCursorUrl}');
      background-position: center;
      background-repeat: no-repeat;
      background-size: contain;
      filter:
        drop-shadow(0 10px 18px rgba(10, 31, 68, 0.22))
        drop-shadow(0 2px 3px rgba(10, 31, 68, 0.18));
    }

    #${ROOT_ID} .yui-guide-plugin-pointer.is-visible {
      opacity: 1;
    }

    #${ROOT_ID} .yui-guide-plugin-pointer.is-pressed {
      background-image: url('${clickGhostCursorUrl}');
      scale: 1;
    }

    #${ROOT_ID}.is-angry .yui-guide-plugin-backdrop-fill {
      fill: rgba(58, 10, 10, 0.82);
    }

    #${ROOT_ID}.is-angry .yui-guide-plugin-spotlight {
      opacity: 0 !important;
      display: none !important;
      animation: none;
    }

    #${ROOT_ID}.is-angry .yui-guide-plugin-backdrop-cutout {
      visibility: hidden !important;
      display: none !important;
    }

    @media (max-width: 768px) {
      #${ROOT_ID} .yui-guide-plugin-control-banner {
        top: max(56px, calc(env(safe-area-inset-top) + 56px));
        max-width: calc(100vw - 28px);
        font-size: 12px;
      }
    }

    @keyframes yui-guide-plugin-pulse {
      0%, 100% { transform: scale(1); }
      50% { transform: scale(1.02); }
    }

    @keyframes yui-guide-plugin-spotlight-sheen {
      0%,
      62% {
        opacity: 0;
        transform: translateX(0) skewX(-12deg);
      }
      78% {
        opacity: 0.42;
      }
      100% {
        opacity: 0;
        transform: translateX(420%) skewX(-12deg);
      }
    }

    @media (prefers-reduced-motion: reduce) {
      #${ROOT_ID} .yui-guide-plugin-control-banner,
      #${ROOT_ID} .yui-guide-plugin-spotlight,
      #${ROOT_ID} .yui-guide-plugin-spotlight-sweep::before,
      #${ROOT_ID} .yui-guide-plugin-pointer {
        animation: none !important;
        transition: none !important;
      }
    }
  `
  document.head.appendChild(style)
}
