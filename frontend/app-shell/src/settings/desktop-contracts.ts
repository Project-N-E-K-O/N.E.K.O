// The desktop bridge returns mixed data. Keep unrecognized keys opaque while
// documenting the fields owned by the settings host and the preload.
export type Values = Record<string, unknown>;
export interface SettingsSnapshot extends Values {
    petPrefs?: Values;
    darkMode?: boolean;
    languageLabels?: Values;
    platform?: string;
    section?: string;
    sectionRequest?: number;
}

export interface DesktopSettingsBridge {
    getSnapshot(): unknown;
    applyPatch(key: string, value: unknown): unknown;
    invoke(action: string, payload?: unknown): unknown;
    ready(): void;
    onChanged?(accept: (snapshot: unknown) => void): (() => void) | void;
    onNotice?(accept: (notice: unknown) => void): (() => void) | void;
    importStartupMedia?(file: unknown, dimensions: { width: number; height: number }): unknown;
}

export type Availability = (snapshot: SettingsSnapshot) => boolean;
export interface DesktopKey {
    read(snapshot: SettingsSnapshot): unknown;
    write?(value: unknown): [string, unknown];
    set?(bridge: DesktopSettingsBridge, value: unknown, snapshot: SettingsSnapshot): unknown;
    available?: Availability;
}
export interface DesktopAction {
    run(bridge: DesktopSettingsBridge, payload: unknown, snapshot: SettingsSnapshot): unknown;
    available?: Availability;
}

export interface DesktopKeys {
    keys: Record<string, DesktopKey>;
    actions: Record<string, DesktopAction>;
}
export interface Palette {
    id: string;
    base: string;
}

export type SnapshotListener = (snapshot: SettingsSnapshot) => void;
export interface ShellProvider {
    readonly name: 'shell';
    readonly bridge: DesktopSettingsBridge;
    keys(): string[];
    has(key: string): boolean;
    isAvailable(key: string): boolean;
    settlesLater(): boolean;
    get(key: string): unknown;
    preview(key: string, value: unknown): void;
    set(key: string, value: unknown): Promise<boolean>;
    read(): Promise<Values>;
    canRun(action: string): boolean;
    run(action: string, payload?: unknown): Promise<{ ok: boolean }>;
    start(): Promise<SettingsSnapshot>;
    stop(): void;
    getSnapshot(): SettingsSnapshot;
    onSnapshot(listener: SnapshotListener): () => void;
}

export interface SettingsHost extends Window {
    nekoDesktopSettings?: DesktopSettingsBridge;
    nekoWindowControl?: { minimize?(): Promise<unknown>; maximize?(): Promise<unknown> };
    nekoWindowControls?: { init(): void };
    NekoSettingsDesktopKeys?: DesktopKeys;
    NekoSettingsShellProvider?: {
        create(bridge: DesktopSettingsBridge, options?: { onSnapshot?: SnapshotListener }): ShellProvider;
        PET_META_KEYS: Set<string>;
    };
    NekoSettingsStore?: {
        provider: string;
        use(provider: ShellProvider): void;
        notifyExternalChange?(key: string | null): void;
        notifyNotice?(notice: object): void;
    };
    NekoSettingsWindow?: {
        readonly provider: ShellProvider | null;
        readonly section: string | null;
        start(): Promise<void>;
    };
    NekoAvatarMenu?: { openSettings(trigger: null, prefix: string, section: string): void };
    nekoTheme?: {
        palettes?: {
            get(id: unknown): Palette | undefined;
            list(): Palette[];
            current(): string;
            set(id: string): void;
        };
    };
    t?: (key: string, replacements?: Values) => string;
    i18n?: { isInitialized?: boolean };
}
