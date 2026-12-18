/**
 * window.NekoIcons: the shared icon registry from static/avatar/avatar-ui-icons.js.
 * It is a classic script the pages load before app-shell, so it may be absent
 * on a page that does not load it; callers check before use.
 */
export interface NekoIconOptions {
    /** Draw as an entry icon (papercut by day, line by night) when the name has a papercut layer. */
    entry?: boolean;
    className?: string;
}

export interface NekoIconsApi {
    create(name: string, options?: NekoIconOptions): SVGSVGElement;
    /** Redraw an <svg> already in the page as this icon; its other classes stay. */
    set<T extends Element>(svg: T, name: string, options?: Pick<NekoIconOptions, 'entry'>): T;
    /** Fill the placeholders (<svg data-nk-icon="...">) under root, or the whole document. */
    hydrate(root?: ParentNode | null): void;
    has(name: string): boolean;
    /** Only the markup inside <svg>; empty for an unknown name. */
    path(name: string): string;
    hasCut(name: string): boolean;
    cut(name: string, id?: string): string;
}
