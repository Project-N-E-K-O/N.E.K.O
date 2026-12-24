/**
 * frontend/app-shell/src/avatar/home-extras/cat-art-input.ts
 * Pixel-accurate cat art input mask, edge-entry grace, and desktop hover dwell
 * migrated from static/avatar/avatar-ui-buttons/cat-art-input.js.
 *
 * Strictly zero top-level side effects: `window.NekoCatArtInput` is exposed
 * only when `initCatArtInput()` executes via
 * `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-home-extras')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

declare global {
    interface Window {
        NekoCatArtInput?: any;
        NekoCatEdgeLift?: any;
        NekoEdgePeekController?: any;
        NekoCatResourceRegistry?: any;
        nekoFramePacing?: any;
    }
}

export function initCatArtInput(): any {
    if (typeof window === 'undefined') return null;
    if (window.NekoCatArtInput) return window.NekoCatArtInput;

    const overlays = new WeakMap<object, any>();
    const svgNamespace = 'http://www.w3.org/2000/svg';
    const hoverDelayMs = 500;
    const edgeEntryGraceMs = 2000;
    const maxHoverDrift = 6;
    const maxSampleGapMs = 250;
    const hoverRequired = 'data-neko-cat-hover-required';
    const hoverReady = 'data-neko-cat-hover-ready';
    const edgeEntryReady = 'data-neko-cat-edge-entry-ready';
    const maskReady = 'data-neko-cat-art-mask';
    const changed = (): boolean => window.dispatchEvent(new Event('neko:cat-hit-area-change'));
    let hover: any = null;
    let previousPointer: any = null;

    function schedulePacedFrame(callback: () => void): any {
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        if (pacing && typeof pacing.requestPacedFrame === 'function') {
            return pacing.requestPacedFrame(callback);
        }
        return requestAnimationFrame(callback);
    }

    function endHover(): void {
        if (!hover) return;
        const { layer, edgeEntryTimer, sampleTimer } = hover;
        hover = null;
        clearTimeout(edgeEntryTimer);
        clearTimeout(sampleTimer);
        overlays.get(layer)?.reach?.retreat();
        layer.removeAttribute(edgeEntryReady);
        if (layer.hasAttribute(hoverReady)) {
            layer.removeAttribute(hoverReady);
            changed();
        }
    }

    function allowsPointerInput(target: any): boolean {
        const layer = target?.closest?.('[data-neko-goodbye-idle-appearance="cat"]')
            ?.querySelector('.neko-idle-return-hit-area');
        if (overlays.get(layer)?.cancelLift) return false;
        if (target?.closest?.('.neko-idle-thought-bubble')) return true;
        return !hasMask(layer) || !layer.hasAttribute(hoverRequired) || layer.hasAttribute(hoverReady);
    }

    function isLifting(button: any): boolean {
        const layer = button?.querySelector?.('.neko-idle-return-hit-area');
        return !!overlays.get(layer)?.cancelLift;
    }

    function cancelLift(overlay: any): void {
        const cancel = overlay.cancelLift;
        const reach = overlay.reach;
        overlay.cancelLift = null;
        overlay.reach = null;
        reach?.stop();
        cancel?.();
    }

    function reachCat(layer: any): any {
        const overlay = overlays.get(layer);
        if (overlay.reach) return overlay.reach;
        const lift = window.NekoCatEdgeLift;
        if (!lift) return;
        const raster = pixelRaster(layer);
        const button = layer.parentElement;
        const container = button.parentElement;
        const controller = window.NekoEdgePeekController;
        const edge = controller?.getActiveEdge(button);
        if (!raster || !edge) return;
        const { frame } = raster;
        const reach = lift.play({
            container, raster, edge, reachMs: hoverDelayMs, mode: controller.getActiveMode(button),
        }, (grip: { x: number; y: number }, crown: { x: number; y: number }) => {
            overlay.cancelLift = null;
            if (controller.releaseCat(button)) {
                window.dispatchEvent(new CustomEvent('neko:return-ball-manual-move', {
                    detail: { container, reason: 'return-ball-edge-pull' },
                }));
                for (const live of overlay.frames.values()) syncPlacement(live);
                const liveFrame = frame.svg.isConnected ? frame : overlay.frames.values().next().value;
                const bounds = container.getBoundingClientRect();
                let gripX = bounds.left + bounds.width / 2;
                let gripY = bounds.top + bounds.height * 0.22;
                if (liveFrame?.svg.isConnected) {
                    const [a, b, c, d, x, y] = measureFrame(liveFrame);
                    const crownX = crown.x * liveFrame.canvas.width / frame.canvas.width;
                    const crownY = crown.y * liveFrame.canvas.height / frame.canvas.height;
                    gripX = x + a * crownX + c * crownY;
                    gripY = y + b * crownX + d * crownY;
                }
                Object.assign(container.style, {
                    left: `${bounds.left + grip.x - gripX}px`,
                    top: `${bounds.top + grip.y - gripY}px`,
                    right: '', bottom: '', transform: 'none',
                });
            }
            changed();
        }, () => {
            if (overlay.reach === reach) overlay.reach = null;
            if (overlay.cancelLift === reach.stop) {
                overlay.cancelLift = null;
                changed();
            }
        });
        overlay.reach = reach;
        return reach;
    }

    function isCatDragActive(layer: any): boolean {
        return !!layer.closest('[data-dragging="pending"], [data-dragging="true"]');
    }

    function beginEdgeEntryGrace(layer: any, overlay: any): void {
        if (!overlay.edgeEntryPending || !layer.getClientRects().length
            || getComputedStyle(layer).visibility !== 'visible') return;
        overlay.edgeEntryPending = false;
        endHover();
        const entry: any = { layer, edgeEntry: true, readyUntil: performance.now() + edgeEntryGraceMs };
        hover = entry;
        entry.edgeEntryTimer = setTimeout(() => {
            if (hover === entry && !isCatDragActive(layer)) endHover();
        }, edgeEntryGraceMs);
        layer.setAttribute(edgeEntryReady, '');
        layer.setAttribute(hoverReady, '');
        changed();
    }

    function canRedragDuringEdgeEntry(target: any): boolean {
        if (!hover?.edgeEntry || performance.now() >= hover.readyUntil) return false;
        const { layer } = hover;
        return layer.hasAttribute(hoverReady)
            && target?.closest?.('.neko-idle-return-button-container')
                === layer.closest('.neko-idle-return-button-container');
    }

    function setScreenEdgeAttached(button: any, attached: boolean): void {
        const layer = button.querySelector('.neko-idle-return-hit-area');
        const overlay = overlays.get(layer);
        if (!overlay?.dwellSupported || layer.hasAttribute(hoverRequired) === attached) return;
        if (!attached) cancelLift(overlay);
        layer.toggleAttribute(hoverRequired, attached);
        if (hover?.layer === layer) endHover();
        overlay.edgeEntryPending = attached;
        beginEdgeEntryGrace(layer, overlay);
        changed();
    }

    function sampleDesktopPointer(point: any): void {
        if (!Number.isFinite(point?.x) || !Number.isFinite(point?.y)) {
            previousPointer = null;
            if (!hover?.edgeEntry) endHover();
            return;
        }
        const now = performance.now();
        const x = point.screenX ?? point.x;
        const y = point.screenY ?? point.y;
        const moved = previousPointer && (x !== previousPointer.x || y !== previousPointer.y);
        const interrupted = previousPointer && now - previousPointer.at > maxSampleGapMs;
        previousPointer = { x, y, at: now };

        const covered = point.overChatWindow || point.overCoveringAppWindow;
        if (hover?.readyUntil) {
            const { layer, readyUntil } = hover;
            if (layer.isConnected) {
                // A press that began on the cat keeps ownership until its drag ends.
                if (!covered && (point.nativeInputCaptureActive || isCatDragActive(layer))) return;
                if (now < readyUntil) {
                    // App windows keep priority without consuming the cat's remaining grace period.
                    const acceptsInput = !covered;
                    if (layer.hasAttribute(hoverReady) !== acceptsInput) {
                        layer.toggleAttribute(hoverReady, acceptsInput);
                        changed();
                    }
                    return;
                }
            }
            endHover();
        }
        if (covered || point.mouseButtonDown) {
            endHover();
            return;
        }
        if (interrupted) endHover();

        const hoverLayer = hover?.layer;
        const drift = hover && Math.hypot(x - hover.x, y - hover.y);
        // A replacement may briefly have no pixels to sample. Keep the current dwell
        // while the pointer is still, and require a painted hit before grabbing.
        const keepHover = hoverLayer && (containsPaintedPixel(hoverLayer, point)
            || (drift <= maxHoverDrift && overlays.get(hoverLayer)?.maskPending && !pixelRaster(hoverLayer)));
        const layer = keepHover
            ? hoverLayer
            : [...document.querySelectorAll(`.neko-idle-return-hit-area[${hoverRequired}]`)]
                .find(candidate => candidate !== hoverLayer && !overlays.get(candidate)?.cancelLift
                    && containsPaintedPixel(candidate, point));
        if (!layer) {
            endHover();
            return;
        }
        let restart = false;
        if (layer !== hover?.layer) {
            endHover();
            // A roaming cat can pass under an idle mouse without arming itself.
            if (!moved) return;
            hover = { layer, x, y, since: now };
            restart = true;
        } else if (drift > maxHoverDrift) {
            Object.assign(hover, { x, y, since: now });
            restart = true;
        }
        const reach = reachCat(layer);
        if (restart) reach?.resume();
        const entry = hover;
        clearTimeout(entry.sampleTimer);
        entry.sampleTimer = setTimeout(() => {
            if (hover === entry) endHover();
        }, maxSampleGapMs);
        if (!reach || now - entry.since < hoverDelayMs) return;
        const raster = pixelRaster(layer, point);
        if (raster && reach.grabCat(raster.frame.canvas)) {
            const overlay = overlays.get(layer);
            overlay.reach = null;
            overlay.cancelLift = reach.stop;
            endHover();
            changed();
        }
    }

    function opaqueRects(
        rgba: Uint8ClampedArray,
        width: number,
        height: number,
        step = 1,
    ): Array<{ x: number; y: number; width: number; height: number }> {
        const rects: Array<{ x: number; y: number; width: number; height: number }> = [];
        let previous = new Map<string, { x: number; y: number; width: number; height: number }>();
        for (let y = 0; y < height; y += step) {
            const row = new Map<string, { x: number; y: number; width: number; height: number }>();
            let start = -1;
            for (let x = 0; x < width + step; x += step) {
                let opaque = x < width;
                // A larger native cell is included only if every pixel it covers is visible.
                for (let dy = y; opaque && dy < Math.min(y + step, height); dy++) {
                    for (let dx = x; dx < Math.min(x + step, width); dx++) {
                        if (!rgba[(dy * width + dx) * 4 + 3]) { opaque = false; break; }
                    }
                }
                if (opaque && start < 0) start = x;
                if (opaque || start < 0) continue;
                const runWidth = Math.min(x, width) - start;
                const key = `${start}:${runWidth}`;
                const rowHeight = Math.min(step, height - y);
                const rect = previous.get(key) || { x: start, y, width: runWidth, height: 0 };
                if (!rect.height) rects.push(rect);
                rect.height += rowHeight;
                row.set(key, rect);
                start = -1;
            }
            previous = row;
        }
        return rects;
    }

    function createFrame(art: any, layer: any, onFrameChange: (frame: any) => void): any {
        const surface = document.createElement('div');
        surface.className = 'neko-cat-art-frame';
        const canvas = document.createElement('canvas');
        const context = canvas.getContext('2d', { willReadFrequently: true })!;
        const svg = document.createElementNS(svgNamespace, 'svg');
        const shape = document.createElementNS(svgNamespace, 'path');
        const anchors = Array.from({ length: 3 }, () => {
            const anchor = document.createElementNS(svgNamespace, 'rect');
            anchor.setAttribute('width', '1');
            anchor.setAttribute('height', '1');
            anchor.setAttribute('fill', 'none');
            return anchor;
        });
        svg.append(shape, ...anchors);
        surface.append(canvas, svg);
        layer.appendChild(surface);
        const abort = new AbortController();
        const frame: any = { art, canvas, svg, surface, anchors, revision: 0, url: art.src };
        const frameBottom = window.NekoCatResourceRegistry?.getAppearanceFrameBottom?.(frame.url);
        let decoder: any;
        let timer: any;
        let touchActive = false;
        let disposed = false;

        shape.addEventListener('touchstart', () => { touchActive = true; }, { passive: true });
        const finishTouch = (event: any): void => {
            if (event.targetTouches.length) return;
            touchActive = false;
            if (disposed) schedulePacedFrame(() => surface.remove());
        };
        shape.addEventListener('touchend', finishTouch, { passive: true });
        shape.addEventListener('touchcancel', finishTouch, { passive: true });

        function clearFrame(): void {
            canvas.style.visibility = 'hidden';
            shape.removeAttribute('d');
            frame.revision = 0;
            art.removeAttribute('data-neko-cat-frame-rendered');
        }

        function restoreImage(): void {
            clearFrame();
            onFrameChange(frame);
        }

        function paint(source: any, width: number, height: number): void {
            if (canvas.width !== width || canvas.height !== height || !frame.revision) {
                canvas.width = width;
                canvas.height = height;
                svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
                [[0, 0], [width, 0], [0, height]].forEach(([px, py], index) => {
                    anchors[index].setAttribute('x', String(px - 0.5));
                    anchors[index].setAttribute('y', String(py - 0.5));
                });
            }
            context.clearRect(0, 0, width, height);
            context.drawImage(source, 0, 0);
            const rects = opaqueRects(context.getImageData(0, 0, width, height).data, width, height);
            if (frameBottom != null && rects.length) {
                // Move the picture and its hit mask together, without moving the physics body.
                const bottom = rects.reduce((max, r) => Math.max(max, r.y + r.height), 0);
                const offset = (frameBottom - bottom / height) * 100;
                canvas.style.translate = svg.style.translate = `0 ${offset}%`;
            }
            const path = rects.map(r => `M${r.x} ${r.y}h${r.width}v${r.height}h-${r.width}Z`).join('');
            if (shape.getAttribute('d') !== path) {
                shape.setAttribute('d', path);
                frame.revision++;
                onFrameChange(frame);
            }
            art.setAttribute('data-neko-cat-frame-rendered', '');
        }

        void (async () => {
            try {
                // The HTML image supplies an immediate frame while the animated decoder starts.
                paint(art, art.naturalWidth, art.naturalHeight);
                const ImageDecoderCtor = (window as any).ImageDecoder;
                if (!ImageDecoderCtor) {
                    restoreImage();
                    return;
                }
                const response = await fetch(frame.url, { signal: abort.signal });
                if (abort.signal.aborted) return;
                if (!response.ok) {
                    restoreImage();
                    return;
                }
                // Windows can serve the bundled WebP files as generic binary data.
                // ImageDecoder needs the image type even after the HTML image loaded.
                const mediaType = response.headers.get('content-type')?.split(';')[0];
                const type = mediaType === 'application/octet-stream' && /\.webp(?:[?#]|$)/i.test(frame.url)
                    ? 'image/webp' : mediaType;
                if (!type || !await ImageDecoderCtor.isTypeSupported(type)) {
                    if (abort.signal.aborted) return;
                    restoreImage();
                    return;
                }
                const data = await response.arrayBuffer();
                if (abort.signal.aborted) return;
                decoder = new ImageDecoderCtor({ data, type });
                await decoder.tracks.ready;
                if (abort.signal.aborted) return;
                const track = decoder.tracks.selectedTrack;
                if (!track || track.frameCount <= 1) {
                    decoder.close();
                    decoder = null;
                    return;
                }
                let index = 0;
                let repetitions = 0;
                let nextFrameAt = 0;
                const advance = async (): Promise<void> => {
                    let image: any;
                    try {
                        if (!art.isConnected) {
                            frame.dispose();
                            return;
                        }
                        ({ image } = await decoder.decode({ frameIndex: index }));
                        if (abort.signal.aborted) return;
                        paint(image, image.displayWidth, image.displayHeight);
                        const duration = Math.max(10, (image.duration || 100000) / 1000);
                        const now = performance.now();
                        nextFrameAt = nextFrameAt && nextFrameAt > now - duration ? nextFrameAt + duration : now + duration;
                        index++;
                        if (index === track.frameCount) {
                            if (repetitions++ >= track.repetitionCount) {
                                decoder.close();
                                decoder = null;
                                return;
                            }
                            index = 0;
                        }
                        timer = setTimeout(advance, Math.max(0, nextFrameAt - now));
                    } catch (_) {
                        decoder?.close();
                        decoder = null;
                        if (!abort.signal.aborted) restoreImage();
                    } finally {
                        image?.close();
                    }
                };
                await advance();
            } catch (_) {
                decoder?.close();
                decoder = null;
                if (!abort.signal.aborted) restoreImage();
            }
        })();
        frame.dispose = () => {
            if (disposed) return;
            disposed = true;
            abort.abort();
            clearTimeout(timer);
            decoder?.close();
            decoder = null;
            clearFrame();
            // Touch events keep their original target until the gesture ends.
            if (touchActive) surface.hidden = true;
            else surface.remove();
        };
        return frame;
    }

    function syncPlacement(frame: any): void {
        const { art, surface, canvas, svg } = frame;
        const style = getComputedStyle(art);
        const width = art.offsetWidth;
        const height = art.offsetHeight;
        const scale = Math.min(width / canvas.width, height / canvas.height);
        const imageWidth = canvas.width * scale;
        const imageHeight = canvas.height * scale;
        const bottomAligned = style.objectPosition.endsWith('100%') || style.objectPosition.endsWith(' bottom');
        const placements = {
            left: `${art.offsetLeft}px`, top: `${art.offsetTop}px`, width: `${width}px`, height: `${height}px`,
            transform: style.transform, transformOrigin: style.transformOrigin, zIndex: style.zIndex,
            translate: style.translate, rotate: style.rotate, scale: style.scale,
            opacity: style.opacity, filter: style.filter, visibility: style.visibility,
        };
        const fit = {
            left: `${(width - imageWidth) / 2}px`,
            top: `${(height - imageHeight) * (bottomAligned ? 1 : 0.5)}px`,
            width: `${imageWidth}px`, height: `${imageHeight}px`,
        };
        const key = JSON.stringify([placements, fit]);
        if (frame.placementKey !== key) {
            frame.placementKey = key;
            Object.assign(surface.style, placements);
            Object.assign(canvas.style, fit);
            Object.assign(svg.style, fit);
            svg.style.visibility = Number(style.opacity) === 0 ? 'hidden' : 'inherit';
            changed();
        }
    }

    function hasMask(layer: any): boolean {
        return overlays.get(layer)?.hasMask === true;
    }

    function attach(button: any, layer: any): void {
        const container = button.parentElement;
        if (!container) return;
        const frames = new Map<any, any>();
        const dwellSupported = (window as any).__NEKO_DESKTOP_RUNTIME__?.catArtPointerDwell
            && matchMedia('(any-pointer: fine)').matches;
        const overlay: any = { frames, raster: null, dwellSupported };
        let images: any[] = [];
        function onFrameChange(frame: any): void {
            if (frames.get(frame.art) === frame) syncMask(true);
        }

        function syncMask(geometryChanged = false): void {
            const usable = images.length > 0 && images.every(art => {
                const frame = frames.get(art);
                // A retained frame can fail independently of the replacement request.
                if (!art.complete) return !frame || frame.revision > 0;
                return frame?.revision > 0 && art.src === frame.url;
            });
            const loading = images.some(art => !art.complete);
            const pending = usable && loading && overlay.hasMask === true;
            const masked = usable && (!loading || pending);
            const maskChanged = overlay.hasMask !== masked;
            const pendingChanged = overlay.maskPending !== pending;
            overlay.maskPending = pending;
            if (maskChanged) {
                overlay.hasMask = masked;
                container.toggleAttribute(maskReady, masked);
                if (!masked && hover?.layer === layer && !hover.edgeEntry) endHover();
            }
            if (maskChanged || pendingChanged || geometryChanged) {
                overlay.raster = null;
                changed();
            }
        }
        overlays.set(layer, overlay);
        container.setAttribute('data-neko-cat-art-input', '');
        if (dwellSupported) {
            window.NekoCatEdgeLift?.prepare();
            const guard = (event: any): void => {
                if ((event.type === 'click' && event.detail === 0) || allowsPointerInput(event.target)) return;
                event.preventDefault();
                event.stopImmediatePropagation();
            };
            for (const type of ['pointerdown', 'mousedown', 'touchstart', 'click', 'dblclick', 'auxclick', 'contextmenu']) {
                container.addEventListener(type, guard, { capture: true, passive: false });
            }
        }
        let animation: any;
        const observer = new MutationObserver(records => {
            if (records.some(({ target, attributeName }) => target === container || target === button
                || (attributeName !== 'data-neko-cat-frame-rendered' && (target as any).matches?.('img.neko-idle-return-art')))) {
                schedule();
            }
        });
        const resize = new ResizeObserver(schedule);
        function schedule(): void {
            if (!animation) animation = schedulePacedFrame(update);
        }
        function update(): void {
            animation = 0;
            const active = button.isConnected && getComputedStyle(layer).display !== 'none'
                && getComputedStyle(container).visibility === 'visible';
            if (!active && hover?.layer === layer) endHover();
            if (!active && (overlay.cancelLift || overlay.reach)) {
                cancelLift(overlay);
                changed();
            }
            if (active) beginEdgeEntryGrace(layer, overlay);
            images = active ? [...button.querySelectorAll('img.neko-idle-return-art')] : [];
            let removedFrame = false;
            for (const [art, frame] of frames) {
                // Chromium can clear currentSrc while the replacement is loading.
                // Keep the painted frame and its pixel mask together until the swap.
                const visibleUrl = art.complete ? art.src : (art.currentSrc || frame.url);
                if (!images.includes(art) || frame.url !== visibleUrl) {
                    frame.dispose();
                    resize.unobserve(art);
                    frames.delete(art);
                    removedFrame = true;
                }
            }
            for (const art of images) {
                let frame = frames.get(art);
                if (!frame && art.complete && art.naturalWidth) {
                    frame = createFrame(art, layer, onFrameChange);
                    frames.set(art, frame);
                    resize.observe(art);
                }
                if (frame) syncPlacement(frame);
            }
            syncMask(removedFrame);
            if (!button.isConnected) {
                observer.disconnect();
                resize.disconnect();
            } else if (images.some(art => art.getAnimations().some((effect: any) => effect.playState === 'running'))) {
                schedule();
            }
        }
        observer.observe(container, {
            attributes: true,
            childList: true,
            subtree: true,
        });
        button.addEventListener('load', schedule, true);
        button.addEventListener('error', schedule, true);
        resize.observe(button);
        schedule();
    }

    function measureFrame(frame: any): number[] {
        const [origin, xAxis, yAxis] = frame.anchors.map((anchor: any) => {
            const rect = anchor.getBoundingClientRect();
            return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
        });
        return [(xAxis.x - origin.x) / frame.canvas.width, (xAxis.y - origin.y) / frame.canvas.width,
            (yAxis.x - origin.x) / frame.canvas.height, (yAxis.y - origin.y) / frame.canvas.height, origin.x, origin.y];
    }

    function clipPoints(clip: string, bounds: DOMRect): Array<{ x: number; y: number }> | null {
        if (!clip.startsWith('polygon(')) return null;
        const points = clip.slice(8, -1).split(',').map(point => point.trim().split(/\s+/));
        if (!points.every(point => point.length === 2)) return null;
        const pixels = (value: string, size: number): number => parseFloat(value) * (value.endsWith('%') ? size / 100 : 1);
        return points.map(([px, py]) => ({
            x: bounds.left + pixels(px, bounds.width),
            y: bounds.top + pixels(py, bounds.height),
        }));
    }

    function pixelRaster(layer: any, point?: any): any {
        const overlay = overlays.get(layer);
        if (!overlay?.hasMask || !layer.isConnected || getComputedStyle(layer).display === 'none') return null;
        const frames = [...overlay.frames.values()].filter(frame =>
            frame.revision && getComputedStyle(frame.surface).visibility === 'visible'
            && Number(frame.surface.style.opacity) > 0);
        if (!frames.length) return null;
        const boxes = frames.map(frame => frame.svg.getBoundingClientRect());
        const left = Math.max(0, Math.floor(Math.min(...boxes.map(box => box.left))));
        const top = Math.max(0, Math.floor(Math.min(...boxes.map(box => box.top))));
        const right = Math.min(document.documentElement.clientWidth, Math.ceil(Math.max(...boxes.map(box => box.right))));
        const bottom = Math.min(document.documentElement.clientHeight, Math.ceil(Math.max(...boxes.map(box => box.bottom))));
        if (right <= left || bottom <= top) return null;
        if (point && (point.x < left || point.x >= right || point.y < top || point.y >= bottom)) return null;

        const button = layer.parentElement;
        const clip = clipPoints(getComputedStyle(button).clipPath, button.getBoundingClientRect());
        const matrices = frames.map(measureFrame);
        const key = JSON.stringify([left, top, right, bottom, clip,
            matrices, frames.map(frame => [frame.url, frame.revision])]);
        if (overlay.raster?.key === key) return overlay.raster;
        const mask = document.createElement('canvas');
        mask.width = right - left;
        mask.height = bottom - top;
        const context = mask.getContext('2d', { willReadFrequently: true })!;
        if (clip) {
            context.beginPath();
            clip.forEach(({ x, y }, index) => {
                if (index) context.lineTo(x - left, y - top);
                else context.moveTo(x - left, y - top);
            });
            context.closePath();
            context.clip();
        }
        frames.forEach((frame, index) => {
            const [a, b, c, d, x, y] = matrices[index];
            context.setTransform(a, b, c, d, x - left, y - top);
            context.drawImage(frame.canvas, 0, 0);
        });
        const { width, height, data: rgba } = context.getImageData(0, 0, mask.width, mask.height);
        overlay.raster = { key, left, top, width, height, rgba, frame: frames[0], matrix: matrices[0], clip, nativeRects: new Map() };
        return overlay.raster;
    }

    function containsPaintedPixel(layer: any, point: any): boolean {
        const raster = pixelRaster(layer, point);
        if (!raster) return false;
        const x = Math.floor(point.x) - raster.left;
        const y = Math.floor(point.y) - raster.top;
        return raster.rgba[(y * raster.width + x) * 4 + 3] !== 0;
    }

    function nativeRects(layer: any, budget = 96): Array<{ x: number; y: number; width: number; height: number }> {
        if (budget < 1 || overlays.get(layer)?.cancelLift
            || (layer.hasAttribute(hoverRequired) && !layer.hasAttribute(hoverReady))) return [];
        const raster = pixelRaster(layer);
        if (!raster) return [];
        const cached = raster.nativeRects.get(budget);
        if (cached) return cached;
        const { rgba, left, top, width, height } = raster;
        let rects = opaqueRects(rgba, width, height);
        for (let step = 2; rects.length > budget && step <= 8; step++) {
            rects = opaqueRects(rgba, width, height, step);
        }
        rects = rects.slice(0, budget).map(r => ({ ...r, x: r.x + left, y: r.y + top }));
        raster.nativeRects.set(budget, rects);
        return rects;
    }

    window.NekoCatArtInput = Object.freeze({
        attach, hasMask, nativeRects, sampleDesktopPointer, allowsPointerInput, canRedragDuringEdgeEntry, setScreenEdgeAttached, isLifting,
    });
    return window.NekoCatArtInput;
}
