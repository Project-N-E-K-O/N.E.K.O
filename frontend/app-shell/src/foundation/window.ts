/**
 * The page installs these bridges in stages. Some have narrower declarations in
 * the interpage and UI domains, which only consume a subset of their methods.
 * Keep those declarations intact for other callers.
 */
interface FoundationGlobals {
    t(key: string, fallback?: string | Record<string, any>): string;
    appState: Record<string, any>;
    __NEKO_DESKTOP_RUNTIME__?: { isLinuxX11?: boolean };
    nekoCrossWindowBus?: Record<string, any>;
    nekoTerminalControl?: Record<string, any>;
    nekoSessionControl?: Record<string, any>;
    reactChatWindowHost?: Record<string, any>;
    showSurveyModal(data: unknown): Promise<{ action: string; answers: Record<string, unknown> } | undefined>;
    showProminentNotice(options: Record<string, any>): Promise<any>;
    showStatusToast: ((message: string, ms?: number, options?: Record<string, unknown>) => void)
        & { __nekoDomStatusToast?: boolean };
    handleModelReload(name: string, options?: { throwOnError: boolean }): Promise<unknown>;
}

export type FoundationWindow = Omit<Window, keyof FoundationGlobals>
    & FoundationGlobals & Record<string, any>;
