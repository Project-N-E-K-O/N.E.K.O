/** Translate DOM coordinates and virtual desktop bounds for cropped windows. */



export function _getNekoDesktopVirtualViewportOrigin() {
    const fallbackX = Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : 0;
    const fallbackY = Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : 0;
    try {
        const cropApi = window.__nekoNiriPetPhysicalCrop;
        const cropState = cropApi && typeof cropApi.getState === 'function'
            ? cropApi.getState()
            : null;
        const virtualBounds = cropState && cropState.enabled === true
            ? cropState.virtualBounds
            : null;
        const virtualX = virtualBounds && virtualBounds.x != null
            ? Number(virtualBounds.x)
            : NaN;
        const virtualY = virtualBounds && virtualBounds.y != null
            ? Number(virtualBounds.y)
            : NaN;
        if (virtualBounds && Number.isFinite(virtualX) && Number.isFinite(virtualY)) {
            return { x: virtualX, y: virtualY };
        }
        const offsetX = cropState && cropState.offsetX != null
            ? Number(cropState.offsetX)
            : NaN;
        const offsetY = cropState && cropState.offsetY != null
            ? Number(cropState.offsetY)
            : NaN;
        if (
            cropState
            && (cropState.active === true || cropState.enabled === true)
            && Number.isFinite(offsetX)
            && Number.isFinite(offsetY)
        ) {
            return { x: fallbackX - offsetX, y: fallbackY - offsetY };
        }
    } catch (_: any) {}
    return { x: fallbackX, y: fallbackY };
}

export function _getNekoDesktopVirtualViewportSize() {
    const fallbackWidth = Math.max(1, Number(window.innerWidth) || 1);
    const fallbackHeight = Math.max(1, Number(window.innerHeight) || 1);
    try {
        const cropApi = window.__nekoNiriPetPhysicalCrop;
        const cropState = cropApi && typeof cropApi.getState === 'function'
            ? cropApi.getState()
            : null;
        const virtualBounds = cropState && cropState.enabled === true
            ? cropState.virtualBounds
            : null;
        const width = Number(virtualBounds && virtualBounds.width);
        const height = Number(virtualBounds && virtualBounds.height);
        if (Number.isFinite(width) && width > 0 &&
            Number.isFinite(height) && height > 0) {
            return { width, height };
        }
    } catch (_: any) {}
    return { width: fallbackWidth, height: fallbackHeight };
}

export function _getNekoDesktopVirtualRect(rect?: any) {
    if (!rect || typeof rect !== 'object') return null;
    const left = Number.isFinite(Number(rect.left)) ? Number(rect.left) : Number(rect.x);
    const top = Number.isFinite(Number(rect.top)) ? Number(rect.top) : Number(rect.y);
    const width = Number(rect.width);
    const height = Number(rect.height);
    if (!Number.isFinite(left) || !Number.isFinite(top) ||
        !Number.isFinite(width) || !Number.isFinite(height) ||
        width <= 0 || height <= 0) {
        return null;
    }

    let virtualRect: any = null;
    let fallbackOffsetX = 0;
    let fallbackOffsetY = 0;
    try {
        const cropApi = window.__nekoNiriPetPhysicalCrop;
        const cropState = cropApi && typeof cropApi.getState === 'function'
            ? cropApi.getState()
            : null;
        const offsetX = cropState && cropState.offsetX != null
            ? Number(cropState.offsetX)
            : NaN;
        const offsetY = cropState && cropState.offsetY != null
            ? Number(cropState.offsetY)
            : NaN;
        if (
            cropState
            && (cropState.active === true || cropState.enabled === true)
            && Number.isFinite(offsetX)
            && Number.isFinite(offsetY)
        ) {
            fallbackOffsetX = offsetX;
            fallbackOffsetY = offsetY;
        }
        virtualRect = cropApi && typeof cropApi.toVirtualRect === 'function'
            ? cropApi.toVirtualRect({ x: left, y: top, width, height })
            : null;
    } catch (_: any) {
        virtualRect = null;
    }

    const virtualLeft = virtualRect && virtualRect.x != null
        ? Number(virtualRect.x)
        : NaN;
    const virtualTop = virtualRect && virtualRect.y != null
        ? Number(virtualRect.y)
        : NaN;
    const normalizedLeft = Number.isFinite(virtualLeft) ? virtualLeft : left + fallbackOffsetX;
    const normalizedTop = Number.isFinite(virtualTop) ? virtualTop : top + fallbackOffsetY;
    return {
        x: normalizedLeft,
        y: normalizedTop,
        left: normalizedLeft,
        top: normalizedTop,
        width,
        height,
        right: normalizedLeft + width,
        bottom: normalizedTop + height
    };
}

export function _getNekoDesktopVirtualElementRect(element?: any) {
    if (!element || typeof element.getBoundingClientRect !== 'function') return null;
    try {
        return _getNekoDesktopVirtualRect(element.getBoundingClientRect());
    } catch (_: any) {
        return null;
    }
}
