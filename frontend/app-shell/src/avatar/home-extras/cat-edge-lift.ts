/**
 * frontend/app-shell/src/avatar/home-extras/cat-edge-lift.ts
 * Cat edge-lift canvas animation migrated from
 * static/avatar/avatar-ui-buttons/cat-edge-lift.js.
 *
 * Strictly zero top-level side effects: `window.NekoCatEdgeLift` is exposed
 * only when `initCatEdgeLift()` executes via
 * `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-home-extras')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

declare global {
    interface Window {
        NekoCatEdgeLift?: any;
        nekoFramePacing?: any;
    }
}

export function initCatEdgeLift(): any {
    if (typeof window === 'undefined') return null;
    if (window.NekoCatEdgeLift) return window.NekoCatEdgeLift;

    const lifting = 'data-neko-cat-lifting';
    const openHand = { pinchX: 0.29, pinchY: 0.8, cuffX: 0.805, cuffY: 0.285 };
    const closedHand = { pinchX: 0.338, pinchY: 0.827, cuffX: 0.805, cuffY: 0.294 };
    let hand: HTMLImageElement | undefined;
    let preparation: Promise<any> | undefined;
    let heldExpression: HTMLCanvasElement | null | undefined;
    let expressionPreparation: Promise<any> | undefined;
    let retryHandAt = 0;

    function schedulePacedFrame(callback: (time: number) => void): any {
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        if (pacing && typeof pacing.requestPacedFrame === 'function') {
            return pacing.requestPacedFrame(callback);
        }
        return requestAnimationFrame(callback);
    }

    function cancelPacedFrame(handle: any): void {
        if (!handle) return;
        if (typeof handle === 'function') {
            try { handle(); } catch (_) {}
            return;
        }
        cancelAnimationFrame(handle);
    }

    async function loadHeldExpression(): Promise<HTMLCanvasElement | null> {
        const ImageDecoderCtor = (window as any).ImageDecoder;
        if (!ImageDecoderCtor) return null;
        let decoder: any;
        let image: any;
        try {
            const response = await fetch('/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-2.webp');
            if (!response.ok) return null;
            decoder = new ImageDecoderCtor({ type: 'image/webp', data: await response.arrayBuffer() });
            await decoder.tracks.ready;
            ({ image } = await decoder.decode({ frameIndex: 38 }));
            const { displayWidth: width, displayHeight: height } = image;
            const canvas = document.createElement('canvas');
            canvas.width = width;
            canvas.height = height;
            const context = canvas.getContext('2d')!;
            const sourceNape = Math.round(height * 0.47);
            const targetNape = Math.round(height * 0.58);
            const offsetX = width * 0.018;
            // Align the lifted pose's neck and feet with the idle sprite.
            context.drawImage(image, 0, 0, width, sourceNape, offsetX, targetNape - sourceNape, width, sourceNape);
            context.drawImage(image, 0, sourceNape, width, height - sourceNape,
                offsetX, targetNape, width, height - targetNape);
            return canvas;
        } catch {
            return null;
        } finally {
            image?.close();
            decoder?.close();
        }
    }

    function prepare(): Promise<any> | undefined {
        if (!preparation && Date.now() >= retryHandAt) {
            const image = new Image();
            image.src = '/static/assets/neko-idle/cat-grab-hand.png';
            expressionPreparation ??= loadHeldExpression().then(expression => { heldExpression = expression; });
            preparation = image.decode().then(() => {
                hand = image;
                return expressionPreparation;
            }, () => {
                retryHandAt = Date.now() + 1000;
                preparation = undefined;
            });
        }
        return preparation;
    }

    function inwardDirection(edge: string): { x: number; y: number } {
        return {
            x: Number(edge.includes('left')) - Number(edge.includes('right')),
            y: Number(edge.includes('top')) - Number(edge.includes('bottom')),
        };
    }

    function between(value: number, min: number, max: number): number {
        return Math.max(min, Math.min(value, Math.max(min, max)));
    }

    function smooth(value: number): number {
        const progress = between(value, 0, 1);
        return progress * progress * (3 - 2 * progress);
    }

    function turnToward(from: number, to: number, progress: number): number {
        const delta = to - from;
        return from + Math.atan2(Math.sin(delta), Math.cos(delta)) * progress;
    }

    function visibleGrip(raster: any, target: { x: number; y: number }): { x: number; y: number } {
        const { left, top, width, height, rgba } = raster;
        const x = Math.floor(target.x) - left;
        const y = Math.floor(target.y) - top;
        if (x >= 0 && x < width && y >= 0 && y < height && rgba[(y * width + x) * 4 + 3] >= 128) return target;

        let nearest = target;
        let distance = Infinity;
        for (let row = 0; row < height; row++) {
            const py = top + row + 0.5;
            for (let column = 0; column < width; column++) {
                if (rgba[(row * width + column) * 4 + 3] < 128) continue;
                const px = left + column + 0.5;
                const squared = (px - target.x) ** 2 + (py - target.y) ** 2;
                if (squared >= distance) continue;
                nearest = { x: px, y: py };
                distance = squared;
            }
        }
        return nearest;
    }

    function handEntrance(
        grip: { x: number; y: number },
        direction: { x: number; y: number },
        viewport: { clientWidth: number; clientHeight: number },
        padding: number,
    ): { x: number; y: number } {
        const length = Math.hypot(direction.x, direction.y) || 1;
        const x = direction.x / length;
        const y = x === 0 && direction.y === 0 ? 1 : direction.y / length;
        const horizontal = x ? (grip.x - (x < 0 ? viewport.clientWidth : 0)) / x : Infinity;
        const vertical = y ? (grip.y - (y < 0 ? viewport.clientHeight : 0)) / y : Infinity;
        const distance = Math.max(0, Math.min(horizontal, vertical)) + padding;
        return { x: grip.x - x * distance, y: grip.y - y * distance };
    }

    function drawSleeve(
        context: CanvasRenderingContext2D,
        wrist: { x: number; y: number },
        root: { x: number; y: number },
        angle: number,
        size: number,
        throughTop: boolean,
    ): void {
        const dx = root.x - wrist.x;
        const dy = root.y - wrist.y;
        const length = Math.hypot(dx, dy);
        const nx = -Math.sin(angle);
        const ny = Math.cos(angle);
        const cuffRadius = size * 0.132;
        const handle = Math.min(length * 0.6, size * 0.52);
        const bendLength = throughTop && ny ? Math.min(handle, Math.max(0, dx / ny)) : handle;
        const bendX = wrist.x + ny * bendLength;
        const bendY = wrist.y - nx * bendLength;
        const ax = wrist.x + nx * cuffRadius;
        const ay = wrist.y + ny * cuffRadius;
        const bx = wrist.x - nx * cuffRadius;
        const by = wrist.y - ny * cuffRadius;
        const fabric = context.createLinearGradient(ax, ay, bx, by);
        fabric.addColorStop(0, '#7396bc');
        fabric.addColorStop(0.42, '#abc7e5');
        fabric.addColorStop(1, '#789bc3');
        const outline = Math.max(1, size * 0.015);
        if (throughTop) {
            // Keep a continuous sleeve from the fixed off-screen anchor into the cuff.
            const entryY = -cuffRadius - outline;
            context.beginPath();
            context.moveTo(root.x, root.y);
            context.lineTo(root.x, entryY);
            context.bezierCurveTo(root.x, Math.max(entryY, wrist.y * 0.5), bendX, bendY, wrist.x, wrist.y);
            context.lineJoin = 'round';
            context.lineCap = 'round';
            context.strokeStyle = '#2c354c';
            context.lineWidth = cuffRadius * 2 + outline;
            context.stroke();
            context.strokeStyle = fabric;
            context.lineWidth = cuffRadius * 2 - outline;
            context.stroke();
            return;
        }
        const sleeveRadius = size * 0.19;
        const rootNX = -dy / length * sleeveRadius;
        const rootNY = dx / length * sleeveRadius;
        context.beginPath();
        context.moveTo(ax, ay);
        context.bezierCurveTo(bendX + nx * cuffRadius, bendY + ny * cuffRadius,
            root.x + rootNX - dx * 0.4, root.y + rootNY - dy * 0.4, root.x + rootNX, root.y + rootNY);
        context.lineTo(root.x - rootNX, root.y - rootNY);
        context.bezierCurveTo(root.x - rootNX - dx * 0.4, root.y - rootNY - dy * 0.4,
            bendX - nx * cuffRadius, bendY - ny * cuffRadius, bx, by);
        context.closePath();
        context.fillStyle = fabric;
        context.strokeStyle = '#2c354c';
        context.lineJoin = 'round';
        context.lineWidth = outline;
        context.fill();
        context.stroke();
    }

    function play(
        { container, raster, mode, edge, reachMs }: any,
        onFinish: (end: { x: number; y: number }, crown: { x: number; y: number }) => void,
        onStop: () => void,
    ): any {
        if (!container.isConnected) return null;
        if (!hand) {
            prepare();
            return null;
        }
        const loadedHand = hand;
        const { frame: liveFrame, matrix, clip } = raster;
        const sprite = liveFrame.canvas;
        const crown = { x: sprite.width * 0.5, y: sprite.height * 0.22 };
        const [a, b, c, d, x, y] = matrix;
        const determinant = a * d - b * c;
        if (!determinant) return null;
        const start = { x: x + a * crown.x + c * crown.y, y: y + b * crown.x + d * crown.y };
        const scale = Math.hypot(c, d);
        const facing = determinant < 0 ? -1 : 1;
        const direction = inwardDirection(edge);
        const viewport = document.documentElement;
        const size = sprite.height * scale;
        const halfWidth = sprite.width * scale / 2;
        const mirror = start.x > viewport.clientWidth - size || direction.x < 0 ? -1 : 1;
        const initialAngle = Math.atan2(-c, d);
        const angle = Math.abs(initialAngle) > Math.PI - 0.001 ? mirror * Math.PI : initialAngle;
        const pullDistance = size * 0.22 / (Math.hypot(direction.x, direction.y) || 1);
        const end = {
            x: between(start.x + direction.x * pullDistance, halfWidth, viewport.clientWidth - halfWidth),
            y: between(start.y + direction.y * pullDistance, size * 0.24, viewport.clientHeight - size * 0.8),
        };
        const handSize = between(size * 0.74, 58, 84);
        const gripX = crown.x;
        const gripY = sprite.height * 0.16;
        const grab = visibleGrip(raster, { x: x + a * gripX + c * gripY, y: y + b * gripX + d * gripY });
        const grip = {
            x: (d * (grab.x - x) - c * (grab.y - y)) / determinant,
            y: (a * (grab.y - y) - b * (grab.x - x)) / determinant,
        };
        const settledGrip = { x: end.x + (grip.x - crown.x) * facing * scale, y: end.y + (grip.y - crown.y) * scale };
        const entry = handEntrance(grab, direction, viewport, handSize * 0.36);
        const sleeveRoot = handEntrance(grab, direction, viewport, handSize * 2);
        const atScreenSide = mode === 'drag-edge' && direction.x !== 0 && direction.y === 0;
        const atScreenEnd = mode === 'drag-edge' && direction.x === 0 && direction.y !== 0;
        const hangingFromTop = atScreenEnd && direction.y > 0 && Math.abs(angle) > Math.PI / 2;
        const wristLift = grab.y > handSize * 0.72 ? -1 : 1;
        if (atScreenSide) {
            entry.y += handSize * 0.68 * wristLift;
            sleeveRoot.y += handSize * 0.9 * wristLift;
        }
        if (hangingFromTop) {
            entry.x += handSize * 0.46 * mirror;
            const edgeInset = handSize * 0.22;
            sleeveRoot.x = between(grab.x + handSize * 0.98 * mirror, edgeInset, viewport.clientWidth - edgeInset);
        } else if (atScreenEnd) {
            entry.x += handSize * 0.66 * mirror;
            sleeveRoot.x += handSize * 0.9 * mirror;
        }
        const topEntryAngle = Math.atan2(-0.61, mirror * 0.77);
        const topGripAngle = Math.atan2(0.22, mirror);
        let screenWristAngle: number | undefined;
        if (atScreenSide) screenWristAngle = Math.atan2(wristLift, -direction.x * 0.43);
        if (atScreenEnd) screenWristAngle = Math.atan2(direction.y * 0.26, mirror);
        const handFacing = direction.x === 0 ? mirror : direction.x > 0 ? -1 : 1;
        const radius = Math.ceil(Math.max(Math.hypot(sprite.width, sprite.height) * scale, handSize * 1.4));
        const left = Math.max(0, Math.floor(Math.min(start.x, end.x, grab.x, entry.x) - radius));
        const top = Math.max(0, Math.floor(Math.min(start.y, end.y, grab.y, entry.y) - radius));
        const width = Math.min(viewport.clientWidth, Math.ceil(Math.max(start.x, end.x, settledGrip.x, entry.x) + radius)) - left;
        const height = Math.min(viewport.clientHeight, Math.ceil(Math.max(start.y, end.y, settledGrip.y, entry.y) + radius)) - top;
        if (width <= 0 || height <= 0) return null;

        const canvas = document.createElement('canvas');
        const maybeContext = canvas.getContext('2d');
        if (!maybeContext) return null;
        const context = maybeContext;
        const bounds = container.getBoundingClientRect();
        const density = Math.min(devicePixelRatio || 1, 2);
        canvas.width = Math.ceil(width * density);
        canvas.height = Math.ceil(height * density);
        canvas.className = 'neko-cat-edge-lift';
        canvas.setAttribute('aria-hidden', 'true');
        Object.assign(canvas.style, {
            left: `${left - bounds.left}px`, top: `${top - bounds.top}px`,
            width: `${width}px`, height: `${height}px`,
        });
        const occlusion = new Path2D();
        clip?.forEach(({ x: px, y: py }: { x: number; y: number }, index: number) => {
            if (index) occlusion.lineTo(px, py);
            else occlusion.moveTo(px, py);
        });
        occlusion.closePath();
        const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
        const pullMs = reduced ? 90 : 170;
        const turnMs = (reduced ? 170 : 240) + Math.abs(angle) / Math.PI * 120;
        const turnStart = pullMs;
        const releaseStart = turnStart + turnMs + 65;
        const retreatMs = reduced ? 85 : 160;
        const stageDurations: Record<string, number> = { approaching: reachMs, retreating: retreatMs, lifting: releaseStart + retreatMs };
        const expression = heldExpression;
        const expressionBlendMs = reduced ? 42 : 68;
        const cell = loadedHand.naturalWidth / 2;
        let frame: any;
        let elapsed = 0;
        let lastTime: number | undefined;
        let mixedPose: HTMLCanvasElement | undefined;
        let snapshot: HTMLCanvasElement | undefined;
        let stage = 'approaching';
        let reach = 0;
        let reachFrom = 0;

        function catPose(amount: number): HTMLCanvasElement {
            if (!expression || amount <= 0) return snapshot!;
            if (amount >= 1) return expression;
            if (!mixedPose) {
                mixedPose = document.createElement('canvas');
                mixedPose.width = sprite.width;
                mixedPose.height = sprite.height;
            }
            const mix = mixedPose.getContext('2d')!;
            mix.globalCompositeOperation = 'copy';
            mix.globalAlpha = 1 - amount;
            mix.drawImage(snapshot!, 0, 0);
            mix.globalCompositeOperation = 'lighter';
            mix.globalAlpha = amount;
            mix.drawImage(expression, 0, 0, sprite.width, sprite.height);
            return mixedPose;
        }

        function draw(): void {
            const liftingCat = stage === 'lifting';
            const pull = liftingCat ? smooth(elapsed / pullMs) : 0;
            const turn = liftingCat ? smooth((elapsed - turnStart) / turnMs) : 0;
            const retreat = liftingCat ? smooth((elapsed - releaseStart) / retreatMs) : 0;
            const gripPosX = grab.x + 0.82 * (end.x - start.x) * (pull - turn) + (settledGrip.x - grab.x) * turn;
            const gripPosY = grab.y + 0.82 * (end.y - start.y) * (pull - turn) + (settledGrip.y - grab.y) * turn;
            const closed = liftingCat && elapsed < releaseStart;
            const handPose = closed ? closedHand : openHand;
            const arrival = liftingCat ? 1 - retreat : reach;
            // The fingers curve briefly into view before reaching the top of the head.
            const arc = liftingCat ? 0 : Math.sin(Math.PI * reach) ** 2 * handSize * 0.18;
            const across = hangingFromTop && !liftingCat ? smooth((reach - 0.48) / 0.49) : arrival;
            const handX = entry.x + (gripPosX - entry.x) * across + (atScreenSide ? direction.x * arc : 0);
            const handY = entry.y + (gripPosY - entry.y) * arrival + (atScreenEnd ? direction.y * arc : 0);
            const rootAngle = Math.atan2(sleeveRoot.y - handY, sleeveRoot.x - handX);
            let sleeveAngle = screenWristAngle ?? rootAngle;
            if (hangingFromTop) {
                // Reach down alongside the head, curl toward the grip, then withdraw upward.
                if (!liftingCat) sleeveAngle = turnToward(topEntryAngle, topGripAngle, smooth((reach - 0.70) / 0.27));
                else if (closed) sleeveAngle = turnToward(topGripAngle, rootAngle, smooth((gripPosY - grab.y) / (handSize * 0.5)));
                else sleeveAngle = rootAngle;
            } else if (atScreenEnd && liftingCat) {
                sleeveAngle = turnToward(sleeveAngle, rootAngle, (0.25 * pull + 0.75 * turn) * (1 - retreat));
            }
            const cuffX = handPose.cuffX - handPose.pinchX;
            const cuffY = handPose.cuffY - handPose.pinchY;
            const cuffInset = hangingFromTop ? 0.08 : 0.035;
            const wristDistance = (Math.hypot(cuffX, cuffY) - cuffInset) * handSize;
            if (hangingFromTop && liftingCat) {
                // Keep part of the cuff in frame until the arm starts withdrawing.
                const lowestWrist = handSize * (0.115 - 1.45 * retreat);
                const minimumSine = between((lowestWrist - handY) / wristDistance, -1, 1);
                if (Math.sin(sleeveAngle) < minimumSine) {
                    const visibleAngle = Math.asin(minimumSine);
                    sleeveAngle = mirror > 0 ? visibleAngle : Math.PI - visibleAngle;
                }
            }
            const wristAngle = sleeveAngle - Math.atan2(cuffY, cuffX * handFacing);
            const wrist = { x: handX + Math.cos(sleeveAngle) * wristDistance, y: handY + Math.sin(sleeveAngle) * wristDistance };

            context.setTransform(density, 0, 0, density, -left * density, -top * density);
            context.clearRect(left, top, width, height);
            context.save();
            drawSleeve(context, wrist, sleeveRoot, sleeveAngle, handSize, hangingFromTop);
            context.translate(handX, handY);
            context.rotate(wristAngle);
            context.scale(handFacing, 1);
            context.drawImage(loadedHand, closed ? cell : 0, 0, cell, loadedHand.naturalHeight,
                -handSize * handPose.pinchX, -handSize * handPose.pinchY, handSize, handSize);
            context.restore();

            if (!liftingCat) return;
            context.save();
            if (clip && elapsed < turnStart) context.clip(occlusion);
            context.translate(gripPosX, gripPosY);
            context.rotate(angle * (1 - turn));
            context.scale(facing * scale, scale);
            const expressionAmount = smooth(elapsed / expressionBlendMs)
                * (1 - smooth((elapsed - releaseStart) / expressionBlendMs));
            const pose = catPose(expressionAmount);
            context.drawImage(pose, -grip.x, -grip.y, sprite.width, sprite.height);
            context.restore();
        }

        function stop(): void {
            if (stage === 'stopped') return;
            const liftingCat = stage === 'lifting';
            stage = 'stopped';
            cancelPacedFrame(frame);
            frame = 0;
            canvas.remove();
            if (liftingCat) container.removeAttribute(lifting);
            onStop();
        }

        function startStage(next: string): void {
            stage = next;
            reachFrom = reach;
            elapsed = 0;
            lastTime = undefined;
            if (!frame) frame = schedulePacedFrame(step);
        }

        function resume(): void {
            if (stage === 'approaching' || stage === 'retreating') startStage('approaching');
        }

        function retreat(): void {
            if (stage !== 'approaching') return;
            if (reach > 0) startStage('retreating');
            else stop();
        }

        function grabCat(currentSprite: any): boolean {
            if (stage !== 'approaching' || !container.isConnected) return false;
            snapshot = document.createElement('canvas');
            snapshot.width = sprite.width;
            snapshot.height = sprite.height;
            // Fit a replacement pose into the existing grip without stretching it.
            const fit = Math.min(snapshot.width / currentSprite.width, snapshot.height / currentSprite.height);
            const fittedWidth = currentSprite.width * fit;
            const fittedHeight = currentSprite.height * fit;
            const fittedLeft = (snapshot.width - fittedWidth) * crown.x / snapshot.width;
            const fittedTop = (snapshot.height - fittedHeight) * crown.y / snapshot.height;
            snapshot.getContext('2d')!.drawImage(currentSprite, fittedLeft, fittedTop, fittedWidth, fittedHeight);
            startStage('lifting');
            container.setAttribute(lifting, '');
            draw();
            return true;
        }

        function step(time: number): void {
            frame = 0;
            if (!container.isConnected) {
                stop();
                return;
            }
            // Keep the approach tied to the dwell clock and the pull smooth after a long frame.
            if (lastTime !== undefined) {
                const delta = time - lastTime;
                elapsed += stage === 'lifting' ? Math.min(delta, 40) : delta;
            }
            lastTime = time;
            const duration = stageDurations[stage];
            if (stage === 'approaching') {
                const progress = between(elapsed / duration, 0, 1);
                reach = reachFrom + (0.97 - reachFrom) * (1 - (1 - progress) ** 3);
            } else if (stage === 'retreating') {
                reach = reachFrom * (1 - smooth(elapsed / duration));
            }
            draw();
            if (elapsed < duration) {
                frame = schedulePacedFrame(step);
            } else if (stage === 'lifting') {
                try {
                    onFinish(end, crown);
                } finally {
                    stop();
                }
            } else if (stage === 'retreating') {
                stop();
            }
        }

        container.prepend(canvas);
        draw();
        frame = schedulePacedFrame(step);
        return { resume, grabCat, retreat, stop };
    }

    window.NekoCatEdgeLift = Object.freeze({ prepare, play });
    return window.NekoCatEdgeLift;
}
