/**
 * app-react-chat-window/yarn-ball.js
 * The chat yarn ball's shared geometry: one ball, one tail shape, used by
 *  - the React compact bar (the ball in the bar and the pull-the-tail fold),
 *  - the host's minimized ball (tail swing, tug on a new reply, tuck in the playground),
 *  - scripts/generate_yarn_ball_assets.py (the static images and the desktop frame strips).
 * The SPEC block between the yarn-spec markers is plain JSON: the asset script reads it
 * from this file, so the drawn tail and the exported images never drift apart.
 * Classic global script: defines window.NekoYarnBall.
 */
(function () {
    'use strict';

    /* yarn-spec:begin */
    var SPEC = {
        "unit": 52,
        "visibleRatio": 0.9615,
        "root": { "angle": 0.84, "radius": 23 },
        "tail": {
            "length": 60,
            "segments": [[19, 0.40], [22, 0.45], [7, 0.15]],
            "leadBend": 1.9,
            "leadBendUntil": 0.22,
            "leadBack": -7.6,
            "endBend": 3.3
        },
        "pose": {
            "hang": { "angle": 52, "curl": 1 },
            "ground": { "angle": 4, "curl": 0.5 },
            "straight": { "angle": -4, "curl": 0 }
        },
        "stroke": { "edge": 3.3, "fill": 1.9, "core": 0.7 },
        "color": { "edge": "#4499cb", "fill": "#a6def8", "core": "#effaff", "coreOpacity": 0.85 },
        "desktop": { "frame": 58, "bodyCenter": [23.75, 24.6], "bodyVisible": 42 },
        "web": { "box": 51, "bodyCenter": [20.9, 21.5], "bodyVisible": 37.4, "barVisible": 36.5 },
        "playground": { "canvas": 512, "inset": 62 }
    };
    /* yarn-spec:end */

    var TAIL = SPEC.tail;
    var SEGMENTS = TAIL.segments;
    var I_LOOP = SEGMENTS[0][0];
    var I_END = I_LOOP + SEGMENTS[1][0];
    var I_LAST = I_END + SEGMENTS[2][0];
    var R_LOOP = TAIL.length * SEGMENTS[1][1] / (2 * Math.PI);
    var HALF = SPEC.unit / 2;
    var ROOT = {
        x: HALF + SPEC.root.radius * Math.cos(SPEC.root.angle),
        y: HALF + SPEC.root.radius * Math.sin(SPEC.root.angle)
    };

    /**
     * The tail as a polyline in spec units (body box SPEC.unit square, origin at its top-left).
     * len: 0..1 how much of the tail is out; angDeg: start direction (0 = right, positive = down);
     * curl: 0 = straight, 1 = the resting curl (lead droops, bends back, one loop, a short end).
     * The point count never changes (I_LAST + 1), so two poses can be blended point by point.
     */
    function buildTail(len, angDeg, curl) {
        var pts = [[ROOT.x, ROOT.y]];
        var x = ROOT.x;
        var y = ROOT.y;
        var th = angDeg * Math.PI / 180;
        var u = 0;
        for (var si = 0; si < SEGMENTS.length; si++) {
            var n = SEGMENTS[si][0];
            var du = SEGMENTS[si][1] / n;
            for (var i = 0; i < n; i++) {
                var um = u + du / 2;
                var kap;
                if (si === 0) kap = um < TAIL.leadBendUntil ? TAIL.leadBend : TAIL.leadBack;
                else if (si === 1) kap = -2 * Math.PI / SEGMENTS[1][1];
                else kap = TAIL.endBend;
                th += kap * curl * du * len;
                x += Math.cos(th) * TAIL.length * du * len;
                y += Math.sin(th) * TAIL.length * du * len;
                pts.push([x, y]);
                u += du;
            }
        }
        return pts;
    }

    /** Smooth SVG path through pts[from..to] (quadratic midpoints), each point mapped by xf. */
    function smoothPath(pts, from, to, xf) {
        from = from || 0;
        to = to == null ? pts.length - 1 : to;
        var map = typeof xf === 'function' ? xf : null;
        var p = function (i) { return map ? map(pts[i]) : pts[i]; };
        var a = p(from);
        var d = 'M' + a[0].toFixed(2) + ' ' + a[1].toFixed(2);
        for (var i = from + 1; i < to; i++) {
            var c = p(i);
            var n = p(i + 1);
            d += 'Q' + c[0].toFixed(2) + ' ' + c[1].toFixed(2) + ' '
                + ((c[0] + n[0]) / 2).toFixed(2) + ' ' + ((c[1] + n[1]) / 2).toFixed(2);
        }
        var l = p(to);
        return d + 'L' + l[0].toFixed(2) + ' ' + l[1].toFixed(2);
    }

    window.NekoYarnBall = Object.freeze({
        SPEC: SPEC,
        ROOT: ROOT,
        R_LOOP: R_LOOP,
        I_LOOP: I_LOOP,
        I_END: I_END,
        I_LAST: I_LAST,
        buildTail: buildTail,
        smoothPath: smoothPath
    });
})();
