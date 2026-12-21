/**
 * frontend/app-shell/src/chat-host/minimized-yarn-ball.ts
 * The web minimized yarn ball: the same ball the compact bar folds into.
 *  - body: img.react-chat-minimized-icon (body-only drawing), turned / squeezed / leaned by script;
 *  - tail: a vector curve (window.NekoYarnBall), swings when the ball is dragged, is tugged twice
 *    when a new reply arrives, is reeled in while the ball rolls in the playground or the cat plays with it;
 *  - an unread star and a soft ping, both drawn by CSS (static/css/chat-yarn-ball.css).
 * Desktop builds show their own native ball window, so nothing here runs in the Electron chat window,
 * except the same-window desktop chat page (the bar and the ball share one page on top of the avatar
 * window): there this ball is the only one, and it plays the appear motion below when it lands.
 * Installed between the idle dock and the public host API.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { getChatHostContext, requireBinding } from './context';

function getDefaultWindow(): any {
    if (typeof window !== 'undefined') return window;
    return globalThis as any;
}

function getDefaultDocument(targetWindow: any): any {
    if (targetWindow && targetWindow.document) return targetWindow.document;
    if (typeof document !== 'undefined') return document;
    return null;
}

export function initMinimizedYarnBall(targetWindow?: any, targetDocument?: any): void {
    const window: any = targetWindow || getDefaultWindow();
    const document: any = targetDocument || getDefaultDocument(window);
    const I = getChatHostContext(window);
    var Y = window.NekoYarnBall;
    if (!Y) return;

    var SPEC = Y.SPEC;
    var WEB = SPEC.web;
    var HALF = SPEC.unit / 2;
    var BODY_BOX = WEB.bodyVisible / SPEC.visibleRatio;      // body drawing incl. its 2% pad
    var K = BODY_BOX / SPEC.unit;                            // spec units -> px
    var CX = WEB.bodyCenter[0];
    var CY = WEB.bodyCenter[1];
    var HANG = SPEC.pose.hang;
    var SVG_NS = 'http://www.w3.org/2000/svg';
    var TUG_MS = 900;
    // The appear motion (the same four curves the desktop frame strip is drawn from,
    // scripts/generate_yarn_ball_assets.py appear_pose): the bar folds into a tail-less ball,
    // then the tail flicks out, swings past the resting angle and settles while the body turns 14 degrees and back.
    var APPEAR_MS = 380;

    function reduced() {
        try {
            return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        } catch (_) {
            return false;
        }
    }
    function clamp(v: any, lo: any, hi: any) { return Math.max(lo, Math.min(hi, v)); }
    function spring(k: any, c: any, x: any) { return { x: x || 0, v: 0, t: x || 0, k: k, c: c }; }
    function stepSpring(s: any, dt: any) {
        var n = Math.max(1, Math.ceil(dt / (1 / 240)));
        var h = dt / n;
        for (var i = 0; i < n; i++) {
            var a = -s.k * (s.x - s.t) - s.c * s.v;
            s.v += a * h;
            s.x += s.v * h;
        }
    }
    function snapSpring(s: any) { s.x = s.t; s.v = 0; }
    function springAtRest(s: any) { return Math.abs(s.x - s.t) < 0.002 && Math.abs(s.v) < 0.01; }

    var st: any = {
        ang: spring(150, 8, HANG.angle),
        curl: spring(130, 10, HANG.curl),
        tuck: spring(220, 30, 0),
        lean: spring(240, 8, 0),
        sq: spring(520, 15, 0),
        tugT: -1,
        vx: 0,
        vy: 0,
        dragging: false,
        lastDrag: null,
        pressed: false,
        raf: 0,
        lastFrame: 0,
        parts: null,
        lastPath: '',
        roll: null,         // rolling into the cat's arms / back out of them: { t0, ms, from: [x, y, s, a], to: [...], spin }
        rollSpin: 0,
        appear: null        // { t0, ms }: the tail flicks out of a tail-less ball
    };

    // The page draws the ball and it is on screen right now, whatever the chat mode already says:
    // when the desktop decides to unfold, the mode is 'compact' before the page has redrawn anything.
    function webBallDrawn() {
        if (typeof I.usesPageMinimizedBall === 'function'
            ? !I.usesPageMinimizedBall()
            : (typeof I.isElectronChatWindow === 'function' && I.isElectronChatWindow())) return false;
        var shell = I.getShell && I.getShell();
        return !!(shell && shell.classList.contains('is-minimized'));
    }

    function webBallActive() {
        return !!I.minimized && webBallDrawn();
    }

    function skinOf(shell: any) {
        return shell ? shell.getAttribute('data-neko-yarn-skin') || '' : '';
    }

    // Where the hover bubble aims: the visible body. The web ball's body sits up-left in the 51px box
    // (the bottom-right is left to the tail), so the box center would put the bubble's tail beside it.
    // Other skins (the playground ball, the legacy breathing ball) fill the box and keep the box.
    I.getMinimizedBallAnchorRect = function getMinimizedBallAnchorRect(handle: any) {
        var r = handle.getBoundingClientRect();
        var shell = I.getShell && I.getShell();
        if (!webBallActive() || skinOf(shell) !== 'yarn' || !(r.width > 0)) return r;
        var k = r.width / WEB.box;
        var half = WEB.bodyVisible / 2 * k;
        var cx = r.left + CX * k;
        var cy = r.top + CY * k;
        return { left: cx - half, right: cx + half, top: cy - half, bottom: cy + half, width: 2 * half, height: 2 * half };
    };

    /* ---------- parts ---------- */
    function makeSvg(className: any) {
        var svg = document.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('class', className);
        svg.setAttribute('aria-hidden', 'true');
        svg.setAttribute('focusable', 'false');
        var widths = [['edge', SPEC.stroke.edge, SPEC.color.edge, 1],
            ['fill', SPEC.stroke.fill, SPEC.color.fill, 1],
            ['core', SPEC.stroke.core, SPEC.color.core, SPEC.color.coreOpacity]];
        widths.forEach(function (w) {
            var p = document.createElementNS(SVG_NS, 'path');
            p.setAttribute('class', className + '__' + w[0]);
            p.setAttribute('fill', 'none');
            p.setAttribute('stroke', w[2]);
            p.setAttribute('stroke-opacity', String(w[3]));
            p.setAttribute('stroke-width', (w[1] * K).toFixed(2));
            p.setAttribute('stroke-linecap', 'round');
            p.setAttribute('stroke-linejoin', 'round');
            svg.appendChild(p);
        });
        return svg;
    }

    // Called by ensureMinimizedBallIcon(): the tail, star and ping sit next to the icon.
    I.ensureMinimizedYarnParts = function ensureMinimizedYarnParts(icon: any) {
        var shell = I.getShell && I.getShell();
        if (!shell || !icon || !icon.parentNode) return null;
        var host = icon.parentNode;
        shell.style.setProperty('--neko-yarn-body-left', (CX - BODY_BOX / 2).toFixed(2) + 'px');
        shell.style.setProperty('--neko-yarn-body-top', (CY - BODY_BOX / 2).toFixed(2) + 'px');
        shell.style.setProperty('--neko-yarn-body-size', BODY_BOX.toFixed(2) + 'px');
        shell.style.setProperty('--neko-yarn-glow', SPEC.color.core);
        primeRollDelay(shell);
        var tail = host.querySelector(':scope > .react-chat-minimized-tail');
        if (!tail) {
            tail = makeSvg('react-chat-minimized-tail');
            host.insertBefore(tail, icon.nextSibling);
        }
        var ping = host.querySelector(':scope > .react-chat-minimized-ping');
        if (!ping) {
            ping = document.createElement('span');
            ping.className = 'react-chat-minimized-ping';
            ping.setAttribute('aria-hidden', 'true');
            host.insertBefore(ping, icon);
        }
        var star = host.querySelector(':scope > .react-chat-minimized-star');
        if (!star) {
            star = document.createElement('span');
            star.className = 'react-chat-minimized-star';
            star.setAttribute('aria-hidden', 'true');
            host.appendChild(star);
        }
        st.parts = { shell: shell, icon: icon, tail: tail, paths: tail.querySelectorAll('path'), ping: ping };
        st.lastPath = '';
        wake();
        return st.parts;
    };

    /* ---------- drawing ---------- */
    function tugEnv(now: any) {
        if (st.tugT < 0) return 0;
        var p = (now - st.tugT) / TUG_MS;
        if (p >= 1) {
            st.tugT = -1;
            return 0;
        }
        return Math.max(0, Math.sin(p * Math.PI * 4)) * (1 - 0.35 * p);
    }

    function tailPoints(len: any, ang: any, curl: any, sx: any, sy: any, leanDeg: any, ox: any, oy: any) {
        var pts = Y.buildTail(len, ang, curl);
        var tl = Math.tan(-leanDeg * Math.PI / 180);
        var dy0 = (1 - sy) * BODY_BOX / 2;
        return pts.map(function (p: any) {
            var dx = p[0] - HALF;
            var dy = p[1] - HALF;
            return [CX + ox + K * sx * (dx + tl * dy), CY + oy + dy0 + K * sy * dy];
        });
    }

    function render(now: any) {
        var parts = st.parts;
        if (!parts || !parts.icon.isConnected) return;
        var tug = tugEnv(now);
        var sx = 1 + st.sq.x;
        var sy = 1 - st.sq.x;
        var ox = tug * 1.2;
        var oy = tug * 0.6;
        var lean = st.lean.x;
        var spin = 0;
        var handle = parts.icon.parentNode;
        if (st.roll) {
            var r = st.roll;
            var p = r.ms > 0 ? Math.min(1, (now - r.t0) / r.ms) : 1;
            var e = p * p * (3 - 2 * p);
            var at = function (i: any) { return r.from[i] + (r.to[i] - r.from[i]) * e; };
            spin = r.spin * e;
            if (handle) {
                handle.style.transform = 'translate(' + at(0).toFixed(2) + 'px, ' + at(1).toFixed(2) + 'px) scale(' + at(2).toFixed(4) + ')';
                handle.style.opacity = at(3).toFixed(3);
            }
            if (p >= 1) {
                st.roll = null;
                st.rollSpin = 0;
                if (handle) {
                    handle.style.transform = '';
                    handle.style.opacity = '';
                }
                spin = 0;
            }
        }
        var yarnSkin = skinOf(parts.shell) === 'yarn';
        var appear = yarnSkin ? appearPose(now) : null;
        if (appear) spin += appear.spin;
        // Only the yarn skin's body is ours to turn: in the playground the physics owns the icon's rotation.
        if (yarnSkin) {
            parts.icon.style.transform = 'translate(' + ox.toFixed(2) + 'px, ' + (oy + (1 - sy) * BODY_BOX / 2).toFixed(2) + 'px) '
                + 'skewX(' + (-lean).toFixed(2) + 'deg) scale(' + sx.toFixed(4) + ', ' + sy.toFixed(4) + ') rotate(' + spin.toFixed(2) + 'deg)';
        }
        var len = yarnSkin ? 1 - clamp(st.tuck.x, 0, 1) : 0;
        var tailAng = st.ang.x - tug * 26;
        var tailCurl = clamp(st.curl.x, 0, 1) * (1 - 0.5 * tug);
        if (appear) {
            len = Math.min(len, appear.len);
            tailAng = appear.ang;
            tailCurl = appear.curl;
        }
        var d = '';
        if (len >= 0.02) {
            var pts = tailPoints(len, tailAng, tailCurl, sx, sy, lean, ox, oy);
            d = Y.smoothPath(pts);
        }
        if (d !== st.lastPath) {
            st.lastPath = d;
            for (var i = 0; i < parts.paths.length; i++) {
                if (d) parts.paths[i].setAttribute('d', d);
                else parts.paths[i].removeAttribute('d');
            }
        }
    }

    function easeOut(t: any) { return 1 - Math.pow(1 - t, 3); }
    function easeInOut(t: any) { return t * t * (3 - 2 * t); }
    function clamp01(v: any) { return clamp(v, 0, 1); }

    // null once the motion is over (the springs already rest at the hanging pose).
    function appearPose(now: any) {
        var a = st.appear;
        if (!a) return null;
        var t = a.ms > 0 ? (now - a.t0) / a.ms : 1;
        if (t >= 1) {
            st.appear = null;
            return null;
        }
        if (t <= 0) return { len: 0, ang: HANG.angle, curl: HANG.curl, spin: 0 };
        var s = clamp01(t / 0.9);
        return {
            len: easeOut(clamp01(t / 0.45)),
            ang: HANG.angle + (36 - HANG.angle) * Math.exp(-3.6 * s) * Math.cos(4.6 * s),
            curl: 0.72 + 0.28 * easeInOut(clamp01((t - 0.1) / 0.6)),
            spin: 14 * Math.sin(Math.PI * clamp01(t / 0.6))
        };
    }

    // The ball lands tail-less (the bar's fold ends that way) and the tail flicks out here.
    I.playMinimizedYarnAppear = function playMinimizedYarnAppear() {
        if (!webBallActive() || !st.parts || skinOf(st.parts.shell) !== 'yarn' || reduced()) return false;
        snapSpring(st.ang);
        snapSpring(st.curl);
        st.tuck.x = 0;
        st.tuck.v = 0;
        st.appear = { t0: performance.now(), ms: APPEAR_MS };
        wake();
        return true;
    };

    function settled() {
        return st.tugT < 0 && !st.dragging && !st.pressed && !st.roll && !st.appear
            && Math.abs(st.vx) < 1 && Math.abs(st.vy) < 1
            && springAtRest(st.ang) && springAtRest(st.curl) && springAtRest(st.tuck)
            && springAtRest(st.lean) && springAtRest(st.sq);
    }

    function frame(now: any) {
        st.raf = 0;
        if (!webBallActive() || !st.parts) return;
        var dt = Math.min(0.05, Math.max(0, (now - (st.lastFrame || now)) / 1000));
        st.lastFrame = now;
        var red = reduced();
        if (!st.dragging) {
            var f = Math.pow(0.002, dt);
            st.vx *= f;
            st.vy *= f;
        }
        var swing = clamp(st.vx * 0.09 - st.vy * 0.03, -45, 95);
        st.ang.t = HANG.angle + swing;
        st.curl.t = HANG.curl - Math.min(0.5, Math.abs(swing) / 120);
        st.lean.t = st.dragging ? clamp(st.vx * 0.012, -12, 12) : 0;
        st.sq.t = st.pressed ? 0.11 : 0;
        var shell = st.parts.shell;
        st.tuck.t = skinOf(shell) !== 'yarn' || shell.getAttribute('data-neko-cat1-play-hidden') === 'true' ? 1 : 0;
        [st.ang, st.curl, st.tuck, st.lean, st.sq].forEach(function (s) {
            stepSpring(s, dt);
            if (red) snapSpring(s);
        });
        if (red) st.tugT = -1;
        render(now);
        if (!settled()) st.raf = window.requestAnimationFrame(frame);
    }

    function wake() {
        if (st.raf || !webBallActive()) return;
        st.lastFrame = 0;
        st.raf = window.requestAnimationFrame(frame);
    }

    /* ---------- a new reply: the tail is tugged twice and the ball lights up once ---------- */
    I.pingMinimizedYarnBall = function pingMinimizedYarnBall() {
        if (!webBallActive() || !st.parts || reduced()) return;
        st.tugT = performance.now();
        // The body's own glow on a new reply is the minimized-message rule in index.css (not touched here).
        var ping = st.parts.ping;
        ping.classList.remove('is-pinging');
        void ping.offsetWidth;
        ping.classList.add('is-pinging');
        wake();
    };

    /* ---------- the cat plays with the ball ----------
       The cat's play animation draws its own ball. Instead of vanishing on the spot, our ball reels its
       tail in and rolls into the cat's arms (shrinking to about the size of the one in the animation),
       and when the play is over it rolls back out to where the cat leaves it. The shell stays visible
       for the roll-in: the hide rule in index.css waits --neko-yarn-roll-in. */
    function catCenter() {
        var nodes = document.querySelectorAll('[id$="-return-button-container"]');
        for (var i = 0; i < nodes.length; i++) {
            var r = nodes[i].getBoundingClientRect();
            if (r.width > 0 && r.height > 0) return [r.left + r.width / 2, r.top + r.height * 0.7];
        }
        return null;
    }
    function cssMs(name: any, fallback: any) {
        var raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
        var n = parseFloat(raw);
        if (!isFinite(n)) return fallback;
        return /ms$/.test(raw) ? n : /s$/.test(raw) ? n * 1000 : n;
    }
    function rollWithCat(shell: any, into: any) {
        primeRollDelay(shell);
        if (!st.parts || reduced()) return;
        var cat = catCenter();
        var host = st.parts.icon.parentNode;
        var rect = host && host.getBoundingClientRect();
        if (!cat || !rect || rect.width <= 0) return;
        var bx = rect.left + CX;
        var by = rect.top + CY;
        var dx = cat[0] - bx;
        var dy = cat[1] - by;
        var ms = rollMs();
        var spin = dx / (BODY_BOX / 2) * 57.3;
        var away = [dx, dy, 0.55, 0];
        var here = [0, 0, 1, 1];
        st.roll = { t0: performance.now(), ms: ms, from: into ? here : away, to: into ? away : here, spin: into ? spin : -spin };
        wake();
    }
    function rollMs() { return cssMs('--nk-t-slow', 560) * 1.3; }
    // The hide rule reads this when the attribute lands, which can be before the observer below runs:
    // keep it set ahead of time (0 under reduced motion, so the ball goes at once).
    function primeRollDelay(shell: any) {
        if (shell) shell.style.setProperty('--neko-yarn-roll-in', reduced() ? '0ms' : Math.round(rollMs()) + 'ms');
    }

    function watchShell(shell: any) {
        if (!shell || shell.__nekoYarnWatched || typeof MutationObserver !== 'function') return;
        shell.__nekoYarnWatched = true;
        var wasUnread = shell.hasAttribute('data-minimized-message-unread');
        var wasMinimized = shell.classList.contains('is-minimized');
        var wasPlayHidden = shell.getAttribute('data-neko-cat1-play-hidden') === 'true';
        if (wasMinimized) armEnterGuard();
        new MutationObserver(function () {
            var unread = shell.hasAttribute('data-minimized-message-unread');
            if (unread && !wasUnread && webBallActive()) requireBinding(I, 'pingMinimizedYarnBall')();
            wasUnread = unread;
            var minimized = shell.classList.contains('is-minimized');
            if (minimized && !wasMinimized) {
                armEnterGuard();
                // Same-window desktop page: the bar folded into a tail-less ball right here, so the tail flicks out.
                if (typeof I.isSameWindowChatHost === 'function' && I.isSameWindowChatHost()) requireBinding(I, 'playMinimizedYarnAppear')();
            }
            if (!minimized) st.appear = null;
            wasMinimized = minimized;
            var playHidden = shell.getAttribute('data-neko-cat1-play-hidden') === 'true';
            if (playHidden !== wasPlayHidden && webBallActive() && skinOf(shell) === 'yarn') rollWithCat(shell, playHidden);
            wasPlayHidden = playHidden;
            wake();
        }).observe(shell, {
            attributes: true,
            attributeFilter: ['data-minimized-message-unread', 'data-neko-yarn-skin', 'data-neko-cat1-play-hidden', 'class']
        });
    }

    /* ---------- drag: the ball leans the way it is dragged and its tail trails behind ---------- */
    window.addEventListener('neko:chat-yarn-user-drag', function (event: any) {
        var detail = event && event.detail;
        if (!detail || !detail.screenRect || !webBallActive()) return;
        var r = detail.screenRect;
        var x = r.left + r.width / 2;
        var y = r.top + r.height / 2;
        var t = typeof detail.timestamp === 'number' ? detail.timestamp : Date.now();
        if (detail.phase === 'move' && detail.moved) {
            st.dragging = true;
            if (st.lastDrag) {
                var dt = Math.max(8, t - st.lastDrag.t) / 1000;
                var vx = (x - st.lastDrag.x) / dt;
                var vy = (y - st.lastDrag.y) / dt;
                st.vx += (vx - st.vx) * 0.5;
                st.vy += (vy - st.vy) * 0.5;
            }
            st.lastDrag = { x: x, y: y, t: t };
        } else if (detail.phase === 'end' || detail.phase === 'cancel') {
            st.dragging = false;
            st.lastDrag = null;
            // 拖动结束也就是松手了：换屏后由桌面端发现松手时，本页收不到 pointerup，按下的挤压在这里放开。
            st.pressed = false;
        } else {
            st.lastDrag = { x: x, y: y, t: t };
        }
        wake();
    });

    /* ---------- press: squeezed a little while held ---------- */
    function bindPress() {
        const header: (HTMLElement & { __nekoYarnPress?: boolean }) | null | undefined = I.getHeader && I.getHeader();
        if (!header || header.__nekoYarnPress) return;
        header.__nekoYarnPress = true;
        var release = function () {
            if (!st.pressed) return;
            st.pressed = false;
            wake();
        };
        header.addEventListener('pointerdown', function (e: any) {
            if (!webBallActive() || (e.pointerType === 'mouse' && e.button !== 0)) return;
            if (typeof I.isHostDragActive === 'function' && I.isHostDragActive()) return;
            st.pressed = true;
            wake();
        });
        window.addEventListener('pointerup', release, true);
        window.addEventListener('pointercancel', release, true);
    }

    /* ---------- the same ball stays on screen while the bar takes over ----------
       On restore the host switches the shell back to the bar in one go, but React paints the bar a
       moment later. A copy of the ball is pinned where it was until the bar reports that it has
       drawn the same ball in the same place (or a short timeout passes). */
    var ghost: any = null;
    var ghostTimer = 0;
    I.pinMinimizedYarnGhost = function pinMinimizedYarnGhost() {
        requireBinding(I, 'releaseMinimizedYarnGhost')();
        if (!webBallDrawn() || !st.parts || skinOf(st.parts.shell) !== 'yarn') return null;
        var host = st.parts.icon.parentNode;
        var rect = host && host.getBoundingClientRect();
        if (!rect || rect.width <= 0) return null;
        var g = document.createElement('div');
        g.className = 'react-chat-minimized-ghost';
        g.setAttribute('aria-hidden', 'true');
        g.style.left = rect.left + 'px';
        g.style.top = rect.top + 'px';
        g.style.width = rect.width + 'px';
        g.style.height = rect.height + 'px';
        g.style.setProperty('--neko-yarn-body-left', (CX - BODY_BOX / 2).toFixed(2) + 'px');
        g.style.setProperty('--neko-yarn-body-top', (CY - BODY_BOX / 2).toFixed(2) + 'px');
        g.style.setProperty('--neko-yarn-body-size', BODY_BOX.toFixed(2) + 'px');
        var icon = st.parts.icon.cloneNode(false);
        icon.className = 'react-chat-minimized-ghost__body';
        g.appendChild(icon);
        g.appendChild(st.parts.tail.cloneNode(true));
        document.body.appendChild(g);
        ghost = g;
        ghostTimer = window.setTimeout(I.releaseMinimizedYarnGhost, 400);
        return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
    };
    I.releaseMinimizedYarnGhost = function releaseMinimizedYarnGhost() {
        if (ghostTimer) window.clearTimeout(ghostTimer);
        ghostTimer = 0;
        if (ghost && ghost.parentNode) ghost.parentNode.removeChild(ghost);
        ghost = null;
    };

    /* ---------- a ball that lands under a resting mouse does not open its bubble ----------
       The ball appears where the bar's ball was, i.e. right under the pointer that just clicked it.
       Chrome then reports a pointerenter without the mouse moving, and the preview would pop up.
       Until the mouse really moves, that enter is held back here (capture phase on the shell, so the
       preview's own listener on the handle never sees it); the first real move over the ball replays it. */
    var heldEnter = false;
    var enterNeedsMove = false;
    function armEnterGuard() {
        enterNeedsMove = true;
        heldEnter = false;
    }
    function bindEnterGuard(shell: any) {
        if (!shell || shell.__nekoYarnEnterGuard) return;
        shell.__nekoYarnEnterGuard = true;
        shell.addEventListener('pointerenter', function (e: any) {
            if (e.__nekoYarnReplay || !enterNeedsMove || e.pointerType !== 'mouse') return;
            var handle = I.getHeader && I.getHeader();
            if (e.target !== handle) return;
            heldEnter = true;
            e.stopImmediatePropagation();
        }, true);
        window.addEventListener('pointermove', function (e: any) {
            if (!enterNeedsMove || e.pointerType !== 'mouse') return;
            if (!e.movementX && !e.movementY) return;
            enterNeedsMove = false;
            var handle = I.getHeader && I.getHeader();
            if (!heldEnter || !handle || !webBallActive()) return;
            heldEnter = false;
            if (!handle.matches(':hover')) return;
            var replay: any;
            try {
                replay = new PointerEvent('pointerenter', { pointerType: 'mouse', clientX: e.clientX, clientY: e.clientY });
            } catch (_) {
                return;
            }
            replay.__nekoYarnReplay = true;
            handle.dispatchEvent(replay);
        }, true);
    }
    I.armMinimizedYarnEnterGuard = armEnterGuard;

    I.syncMinimizedYarnBall = function syncMinimizedYarnBall() {
        var shell = I.getShell && I.getShell();
        watchShell(shell);
        bindEnterGuard(shell);
        bindPress();
        if (!webBallActive()) {
            st.dragging = false;
            st.pressed = false;
            st.tugT = -1;
            return;
        }
        wake();
    };
}
