/** API consumed by the desktop overlay, manual screenshot and source selection flows. */
export interface CropOptions {
    recaptureFn?: () => Promise<string | null>;
    onRecaptureImageReady?: () => void | Promise<void>;
    rightClickCancelsAll?: boolean;
    allowPin?: boolean;
    selectionOnly?: boolean;
    copyToClipboard?: boolean;
}

export type CropResult = string | { action: 'pin'; dataUrl: string } | null;

export interface CropController {
    cropImage(dataUrl: string, options?: CropOptions): Promise<CropResult>;
    cancel(): void;
}

export interface Point { x: number; y: number }
export interface CropRect extends Point { w: number; h: number }

interface Stroke {
    color: string;
    width?: number;
}

interface Freehand extends Stroke {
    type: 'pen' | 'highlighter';
    points: Point[];
    alpha?: number;
}

export interface Shape extends Stroke {
    type: 'rect' | 'ellipse' | 'arrow' | 'mosaic';
    x0: number; y0: number; x1: number; y1: number;
    block?: number;
    _cache?: HTMLCanvasElement | null;
}

export interface TextAnnotation extends Stroke, Point {
    type: 'text';
    text: string;
    fontSize: number;
}

interface Watermark extends Stroke, CropRect {
    type: 'watermark';
    text: string;
    fontSize: number;
    alpha: number;
}

export type Draft = Shape | Freehand;
export type Annotation = Draft | TextAnnotation | Watermark;
export type Tool = 'select' | Annotation['type'];
