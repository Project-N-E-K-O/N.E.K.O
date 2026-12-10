export interface NekoUiSectionSpec {
  id: string
  start: string
  end: string | null
}

export declare const NEKO_UI_CORE_SECTIONS: readonly NekoUiSectionSpec[]
export declare const NEKO_UI_BLACKGOLD_SECTION: NekoUiSectionSpec
export declare const NEKO_UI_PAW_KEYFRAMES_SECTION: NekoUiSectionSpec
export declare const NEKO_UI_FLOATBAR_SCRIPT_SECTION: NekoUiSectionSpec
export declare const REQUIRED_CONTRACT_TOKENS: readonly string[]
export declare const REQUIRED_BLACKGOLD_TOKENS: readonly string[]
export declare const REQUIRED_PAW_TOKENS: readonly string[]
export declare const REQUIRED_FLOATBAR_SCRIPT_TOKENS: readonly string[]

export declare function extractNekoUiCore(
  sourceCss: string,
  options?: { assetPrefix?: string },
): string

export declare function extractNekoUiBlackgold(sourceCss: string): string
export declare function extractNekoUiPaw(sourceCss: string): string
export declare function extractNekoUiFloatbarScript(sourceJs: string): string
