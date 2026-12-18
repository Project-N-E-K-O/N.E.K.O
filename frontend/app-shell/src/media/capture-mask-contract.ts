// Geometry relative to the caller's viewport, or normalized to a captured frame.
export type MaskRect = { x: number; y: number; width: number; height: number };
export interface MaskGeometry {
    known: boolean;
    rects: MaskRect[];
    reason?: string;
}

export interface BrowserGeometry {
    innerWidth: number;
    innerHeight: number;
    outerWidth: number;
    outerHeight: number;
    screenX: number;
    screenY: number;
    screenWidth?: number;
    screenHeight?: number;
    multiDisplay: boolean | null;
}

export interface MaskHint {
    sourceId?: string | null;
    via?: 'backend' | 'native' | 'stream';
    stream?: MediaStream | null;
}
export interface MaskContext extends MaskHint {
    captureType?: 'screen' | 'viewport' | null;
    jpegQuality?: number;
}
export interface LocalSample {
    rects: MaskRect[];
    hidden: boolean;
    focused: boolean;
}

export interface MaskSession {
    hint: MaskHint;
    switchedOff?: boolean;
    pending?: Promise<MaskGeometry>;
    displayMediaSeq?: number;
    local?: LocalSample;
    geom?: BrowserGeometry;
}

export interface CaptureMask {
    beginMaskSession(hint?: MaskHint): MaskSession;
    maskFrameForModel(url: string, context: MaskContext, session?: MaskSession | null): Promise<string | null>;
    requestDisplayMedia(devices: MediaDevices, constraints: DisplayMediaStreamOptions): Promise<MediaStream>;
}
