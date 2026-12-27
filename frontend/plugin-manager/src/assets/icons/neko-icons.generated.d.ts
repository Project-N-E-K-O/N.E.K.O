// 生成的文件：src/assets/icons/nekoIcons.mjs 按图标登记表（static/avatar/avatar-ui-icons.js）写的，别手改。
// vite 开发服务和构建开始时会自己重写；nekoIcons.test.ts 核对它和登记表一致。
declare module 'virtual:neko-icons' {
  /** 剪纸层拆开存的样子：整段，或者 [镂空, 主体, 点睛]（拼法见 nekoIconCut） */
  export type NekoIconCut = string | readonly [string, string, string]
  export interface NekoIconDef {
    /** 登记表里的名字 */
    readonly name: string
    /** 细线版（<svg> 里面那一段） */
    readonly line: string
    /** 剪纸层（只有 icon…Entry 带，而且这个名字有剪纸层时才有） */
    readonly cut?: NekoIconCut
  }
  export const NEKO_ICON_MASK: string
  export const NEKO_ICON_CUT: readonly string[]
  /** 剪纸层那一段（和登记表 NekoIcons.cut(name, maskId) 一字不差）；没有剪纸层给空串 */
  export function nekoIconCut(icon: NekoIconDef, maskId: string): string
  /** mic：小图标（细线） */
  export const iconMic: NekoIconDef
  /** mic：入口图标（有剪纸层） */
  export const iconMicEntry: NekoIconDef
  /** mic-off：小图标（细线） */
  export const iconMicOff: NekoIconDef
  /** mic-off：入口图标（有剪纸层） */
  export const iconMicOffEntry: NekoIconDef
  /** star：小图标（细线） */
  export const iconStar: NekoIconDef
  /** star：入口图标（有剪纸层） */
  export const iconStarEntry: NekoIconDef
  /** moon：小图标（细线） */
  export const iconMoon: NekoIconDef
  /** moon：入口图标（有剪纸层） */
  export const iconMoonEntry: NekoIconDef
  /** sun：小图标（细线） */
  export const iconSun: NekoIconDef
  /** sun：入口图标（有剪纸层） */
  export const iconSunEntry: NekoIconDef
  /** sliders：小图标（细线） */
  export const iconSliders: NekoIconDef
  /** sliders：入口图标（有剪纸层） */
  export const iconSlidersEntry: NekoIconDef
  /** cat：小图标（细线） */
  export const iconCat: NekoIconDef
  /** cat：入口图标（有剪纸层） */
  export const iconCatEntry: NekoIconDef
  /** cat-sleep：小图标（细线） */
  export const iconCatSleep: NekoIconDef
  /** cat-sleep：入口图标（有剪纸层） */
  export const iconCatSleepEntry: NekoIconDef
  /** book：小图标（细线） */
  export const iconBook: NekoIconDef
  /** book：入口图标（有剪纸层） */
  export const iconBookEntry: NekoIconDef
  /** bolt：小图标（细线） */
  export const iconBolt: NekoIconDef
  /** bolt：入口图标（有剪纸层） */
  export const iconBoltEntry: NekoIconDef
  /** planet：小图标（细线） */
  export const iconPlanet: NekoIconDef
  /** planet：入口图标（有剪纸层） */
  export const iconPlanetEntry: NekoIconDef
  /** palette：小图标（细线） */
  export const iconPalette: NekoIconDef
  /** palette：入口图标（有剪纸层） */
  export const iconPaletteEntry: NekoIconDef
  /** key：小图标（细线） */
  export const iconKey: NekoIconDef
  /** key：入口图标（有剪纸层） */
  export const iconKeyEntry: NekoIconDef
  /** eye：小图标（细线） */
  export const iconEye: NekoIconDef
  /** eye：入口图标（有剪纸层） */
  export const iconEyeEntry: NekoIconDef
  /** volume：小图标（细线） */
  export const iconVolume: NekoIconDef
  /** volume：入口图标（有剪纸层） */
  export const iconVolumeEntry: NekoIconDef
  /** volume-off：小图标（细线） */
  export const iconVolumeOff: NekoIconDef
  /** volume-off：入口图标（有剪纸层） */
  export const iconVolumeOffEntry: NekoIconDef
  /** lock：小图标（细线） */
  export const iconLock: NekoIconDef
  /** lock：入口图标（有剪纸层） */
  export const iconLockEntry: NekoIconDef
  /** unlock：小图标（细线） */
  export const iconUnlock: NekoIconDef
  /** unlock：入口图标（有剪纸层） */
  export const iconUnlockEntry: NekoIconDef
  /** chev-right：小图标（细线） */
  export const iconChevRight: NekoIconDef
  /** chev-right：入口图标（还没有剪纸层，照旧画细线） */
  export const iconChevRightEntry: NekoIconDef
  /** check：小图标（细线） */
  export const iconCheck: NekoIconDef
  /** check：入口图标（还没有剪纸层，照旧画细线） */
  export const iconCheckEntry: NekoIconDef
  /** x：小图标（细线） */
  export const iconX: NekoIconDef
  /** x：入口图标（还没有剪纸层，照旧画细线） */
  export const iconXEntry: NekoIconDef
  /** external：小图标（细线） */
  export const iconExternal: NekoIconDef
  /** external：入口图标（有剪纸层） */
  export const iconExternalEntry: NekoIconDef
  /** chat：小图标（细线） */
  export const iconChat: NekoIconDef
  /** chat：入口图标（有剪纸层） */
  export const iconChatEntry: NekoIconDef
  /** screen：小图标（细线） */
  export const iconScreen: NekoIconDef
  /** screen：入口图标（有剪纸层） */
  export const iconScreenEntry: NekoIconDef
  /** user：小图标（细线） */
  export const iconUser: NekoIconDef
  /** user：入口图标（有剪纸层） */
  export const iconUserEntry: NekoIconDef
  /** shield：小图标（细线） */
  export const iconShield: NekoIconDef
  /** shield：入口图标（有剪纸层） */
  export const iconShieldEntry: NekoIconDef
  /** gear：小图标（细线） */
  export const iconGear: NekoIconDef
  /** gear：入口图标（有剪纸层） */
  export const iconGearEntry: NekoIconDef
  /** signal：小图标（细线） */
  export const iconSignal: NekoIconDef
  /** signal：入口图标（有剪纸层） */
  export const iconSignalEntry: NekoIconDef
  /** flask：小图标（细线） */
  export const iconFlask: NekoIconDef
  /** flask：入口图标（有剪纸层） */
  export const iconFlaskEntry: NekoIconDef
  /** keycap：小图标（细线） */
  export const iconKeycap: NekoIconDef
  /** keycap：入口图标（有剪纸层） */
  export const iconKeycapEntry: NekoIconDef
  /** flag：小图标（细线） */
  export const iconFlag: NekoIconDef
  /** flag：入口图标（有剪纸层） */
  export const iconFlagEntry: NekoIconDef
  /** puzzle：小图标（细线） */
  export const iconPuzzle: NekoIconDef
  /** puzzle：入口图标（有剪纸层） */
  export const iconPuzzleEntry: NekoIconDef
  /** info：小图标（细线） */
  export const iconInfo: NekoIconDef
  /** info：入口图标（有剪纸层） */
  export const iconInfoEntry: NekoIconDef
  /** plus：小图标（细线） */
  export const iconPlus: NekoIconDef
  /** plus：入口图标（还没有剪纸层，照旧画细线） */
  export const iconPlusEntry: NekoIconDef
  /** chev-left：小图标（细线） */
  export const iconChevLeft: NekoIconDef
  /** chev-left：入口图标（还没有剪纸层，照旧画细线） */
  export const iconChevLeftEntry: NekoIconDef
  /** more：小图标（细线） */
  export const iconMore: NekoIconDef
  /** more：入口图标（还没有剪纸层，照旧画细线） */
  export const iconMoreEntry: NekoIconDef
  /** screenshot：小图标（细线） */
  export const iconScreenshot: NekoIconDef
  /** screenshot：入口图标（有剪纸层） */
  export const iconScreenshotEntry: NekoIconDef
  /** image-add：小图标（细线） */
  export const iconImageAdd: NekoIconDef
  /** image-add：入口图标（有剪纸层） */
  export const iconImageAddEntry: NekoIconDef
  /** props：小图标（细线） */
  export const iconProps: NekoIconDef
  /** props：入口图标（有剪纸层） */
  export const iconPropsEntry: NekoIconDef
  /** translate：小图标（细线） */
  export const iconTranslate: NekoIconDef
  /** translate：入口图标（有剪纸层） */
  export const iconTranslateEntry: NekoIconDef
  /** music：小图标（细线） */
  export const iconMusic: NekoIconDef
  /** music：入口图标（有剪纸层） */
  export const iconMusicEntry: NekoIconDef
  /** export：小图标（细线） */
  export const iconExport: NekoIconDef
  /** export：入口图标（有剪纸层） */
  export const iconExportEntry: NekoIconDef
  /** choices：小图标（细线） */
  export const iconChoices: NekoIconDef
  /** choices：入口图标（有剪纸层） */
  export const iconChoicesEntry: NekoIconDef
  /** gift：小图标（细线） */
  export const iconGift: NekoIconDef
  /** gift：入口图标（有剪纸层） */
  export const iconGiftEntry: NekoIconDef
  /** ticket：小图标（细线） */
  export const iconTicket: NekoIconDef
  /** ticket：入口图标（有剪纸层） */
  export const iconTicketEntry: NekoIconDef
  /** wave：小图标（细线） */
  export const iconWave: NekoIconDef
  /** wave：入口图标（有剪纸层） */
  export const iconWaveEntry: NekoIconDef
  /** minus：小图标（细线） */
  export const iconMinus: NekoIconDef
  /** minus：入口图标（还没有剪纸层，照旧画细线） */
  export const iconMinusEntry: NekoIconDef
  /** lollipop：小图标（细线） */
  export const iconLollipop: NekoIconDef
  /** lollipop：入口图标（有剪纸层） */
  export const iconLollipopEntry: NekoIconDef
  /** paw：小图标（细线） */
  export const iconPaw: NekoIconDef
  /** paw：入口图标（有剪纸层） */
  export const iconPawEntry: NekoIconDef
  /** hammer：小图标（细线） */
  export const iconHammer: NekoIconDef
  /** hammer：入口图标（有剪纸层） */
  export const iconHammerEntry: NekoIconDef
  /** rps：小图标（细线） */
  export const iconRps: NekoIconDef
  /** rps：入口图标（有剪纸层） */
  export const iconRpsEntry: NekoIconDef
  /** play：小图标（细线） */
  export const iconPlay: NekoIconDef
  /** play：入口图标（有剪纸层） */
  export const iconPlayEntry: NekoIconDef
  /** watch：小图标（细线） */
  export const iconWatch: NekoIconDef
  /** watch：入口图标（有剪纸层） */
  export const iconWatchEntry: NekoIconDef
  /** soccer：小图标（细线） */
  export const iconSoccer: NekoIconDef
  /** soccer：入口图标（有剪纸层） */
  export const iconSoccerEntry: NekoIconDef
  /** shuttle：小图标（细线） */
  export const iconShuttle: NekoIconDef
  /** shuttle：入口图标（有剪纸层） */
  export const iconShuttleEntry: NekoIconDef
  /** hoop：小图标（细线） */
  export const iconHoop: NekoIconDef
  /** hoop：入口图标（有剪纸层） */
  export const iconHoopEntry: NekoIconDef
  /** link：小图标（细线） */
  export const iconLink: NekoIconDef
  /** link：入口图标（有剪纸层） */
  export const iconLinkEntry: NekoIconDef
  /** search：小图标（细线） */
  export const iconSearch: NekoIconDef
  /** search：入口图标（有剪纸层） */
  export const iconSearchEntry: NekoIconDef
  /** sticker：小图标（细线） */
  export const iconSticker: NekoIconDef
  /** sticker：入口图标（有剪纸层） */
  export const iconStickerEntry: NekoIconDef
  /** eye-off：小图标（细线） */
  export const iconEyeOff: NekoIconDef
  /** eye-off：入口图标（还没有剪纸层，照旧画细线） */
  export const iconEyeOffEntry: NekoIconDef
  /** trash：小图标（细线） */
  export const iconTrash: NekoIconDef
  /** trash：入口图标（还没有剪纸层，照旧画细线） */
  export const iconTrashEntry: NekoIconDef
  /** edit：小图标（细线） */
  export const iconEdit: NekoIconDef
  /** edit：入口图标（还没有剪纸层，照旧画细线） */
  export const iconEditEntry: NekoIconDef
  /** arrow-up：小图标（细线） */
  export const iconArrowUp: NekoIconDef
  /** arrow-up：入口图标（还没有剪纸层，照旧画细线） */
  export const iconArrowUpEntry: NekoIconDef
  /** arrow-down：小图标（细线） */
  export const iconArrowDown: NekoIconDef
  /** arrow-down：入口图标（还没有剪纸层，照旧画细线） */
  export const iconArrowDownEntry: NekoIconDef
  /** repeat：小图标（细线） */
  export const iconRepeat: NekoIconDef
  /** repeat：入口图标（还没有剪纸层，照旧画细线） */
  export const iconRepeatEntry: NekoIconDef
  /** repeat-one：小图标（细线） */
  export const iconRepeatOne: NekoIconDef
  /** repeat-one：入口图标（还没有剪纸层，照旧画细线） */
  export const iconRepeatOneEntry: NekoIconDef
  /** repeat-off：小图标（细线） */
  export const iconRepeatOff: NekoIconDef
  /** repeat-off：入口图标（还没有剪纸层，照旧画细线） */
  export const iconRepeatOffEntry: NekoIconDef
  /** shuffle：小图标（细线） */
  export const iconShuffle: NekoIconDef
  /** shuffle：入口图标（还没有剪纸层，照旧画细线） */
  export const iconShuffleEntry: NekoIconDef
  /** chevs-left：小图标（细线） */
  export const iconChevsLeft: NekoIconDef
  /** chevs-left：入口图标（还没有剪纸层，照旧画细线） */
  export const iconChevsLeftEntry: NekoIconDef
  /** chevs-right：小图标（细线） */
  export const iconChevsRight: NekoIconDef
  /** chevs-right：入口图标（还没有剪纸层，照旧画细线） */
  export const iconChevsRightEntry: NekoIconDef
  /** rotate：小图标（细线） */
  export const iconRotate: NekoIconDef
  /** rotate：入口图标（还没有剪纸层，照旧画细线） */
  export const iconRotateEntry: NekoIconDef
  /** swap：小图标（细线） */
  export const iconSwap: NekoIconDef
  /** swap：入口图标（还没有剪纸层，照旧画细线） */
  export const iconSwapEntry: NekoIconDef
  /** grid：小图标（细线） */
  export const iconGrid: NekoIconDef
  /** grid：入口图标（还没有剪纸层，照旧画细线） */
  export const iconGridEntry: NekoIconDef
  /** fullscreen：小图标（细线） */
  export const iconFullscreen: NekoIconDef
  /** fullscreen：入口图标（还没有剪纸层，照旧画细线） */
  export const iconFullscreenEntry: NekoIconDef
  /** resize：小图标（细线） */
  export const iconResize: NekoIconDef
  /** resize：入口图标（还没有剪纸层，照旧画细线） */
  export const iconResizeEntry: NekoIconDef
  /** redo：小图标（细线） */
  export const iconRedo: NekoIconDef
  /** redo：入口图标（还没有剪纸层，照旧画细线） */
  export const iconRedoEntry: NekoIconDef
  /** volume-low：小图标（细线） */
  export const iconVolumeLow: NekoIconDef
  /** volume-low：入口图标（还没有剪纸层，照旧画细线） */
  export const iconVolumeLowEntry: NekoIconDef
  /** return：小图标（细线） */
  export const iconReturn: NekoIconDef
  /** return：入口图标（还没有剪纸层，照旧画细线） */
  export const iconReturnEntry: NekoIconDef
  /** drive：小图标（细线） */
  export const iconDrive: NekoIconDef
  /** drive：入口图标（还没有剪纸层，照旧画细线） */
  export const iconDriveEntry: NekoIconDef
  /** eraser：小图标（细线） */
  export const iconEraser: NekoIconDef
  /** eraser：入口图标（还没有剪纸层，照旧画细线） */
  export const iconEraserEntry: NekoIconDef
  /** cursor：小图标（细线） */
  export const iconCursor: NekoIconDef
  /** cursor：入口图标（还没有剪纸层，照旧画细线） */
  export const iconCursorEntry: NekoIconDef
  /** shape-rect：小图标（细线） */
  export const iconShapeRect: NekoIconDef
  /** shape-rect：入口图标（还没有剪纸层，照旧画细线） */
  export const iconShapeRectEntry: NekoIconDef
  /** shape-ellipse：小图标（细线） */
  export const iconShapeEllipse: NekoIconDef
  /** shape-ellipse：入口图标（还没有剪纸层，照旧画细线） */
  export const iconShapeEllipseEntry: NekoIconDef
  /** draw-arrow：小图标（细线） */
  export const iconDrawArrow: NekoIconDef
  /** draw-arrow：入口图标（还没有剪纸层，照旧画细线） */
  export const iconDrawArrowEntry: NekoIconDef
  /** pen：小图标（细线） */
  export const iconPen: NekoIconDef
  /** pen：入口图标（还没有剪纸层，照旧画细线） */
  export const iconPenEntry: NekoIconDef
  /** highlighter：小图标（细线） */
  export const iconHighlighter: NekoIconDef
  /** highlighter：入口图标（还没有剪纸层，照旧画细线） */
  export const iconHighlighterEntry: NekoIconDef
  /** text：小图标（细线） */
  export const iconText: NekoIconDef
  /** text：入口图标（还没有剪纸层，照旧画细线） */
  export const iconTextEntry: NekoIconDef
  /** mosaic：小图标（细线） */
  export const iconMosaic: NekoIconDef
  /** mosaic：入口图标（还没有剪纸层，照旧画细线） */
  export const iconMosaicEntry: NekoIconDef
  /** watermark：小图标（细线） */
  export const iconWatermark: NekoIconDef
  /** watermark：入口图标（还没有剪纸层，照旧画细线） */
  export const iconWatermarkEntry: NekoIconDef
  /** route-elbow：小图标（细线） */
  export const iconRouteElbow: NekoIconDef
  /** route-elbow：入口图标（还没有剪纸层，照旧画细线） */
  export const iconRouteElbowEntry: NekoIconDef
  /** route-curve：小图标（细线） */
  export const iconRouteCurve: NekoIconDef
  /** route-curve：入口图标（还没有剪纸层，照旧画细线） */
  export const iconRouteCurveEntry: NekoIconDef
  /** minimap：小图标（细线） */
  export const iconMinimap: NekoIconDef
  /** minimap：入口图标（还没有剪纸层，照旧画细线） */
  export const iconMinimapEntry: NekoIconDef
  /** dock-corner：小图标（细线） */
  export const iconDockCorner: NekoIconDef
  /** dock-corner：入口图标（还没有剪纸层，照旧画细线） */
  export const iconDockCornerEntry: NekoIconDef
  /** template：小图标（细线） */
  export const iconTemplate: NekoIconDef
  /** template：入口图标（还没有剪纸层，照旧画细线） */
  export const iconTemplateEntry: NekoIconDef
  /** chev-down：小图标（细线） */
  export const iconChevDown: NekoIconDef
  /** chev-down：入口图标（还没有剪纸层，照旧画细线） */
  export const iconChevDownEntry: NekoIconDef
  /** chev-up：小图标（细线） */
  export const iconChevUp: NekoIconDef
  /** chev-up：入口图标（还没有剪纸层，照旧画细线） */
  export const iconChevUpEntry: NekoIconDef
  /** arrow-left：小图标（细线） */
  export const iconArrowLeft: NekoIconDef
  /** arrow-left：入口图标（还没有剪纸层，照旧画细线） */
  export const iconArrowLeftEntry: NekoIconDef
  /** arrow-right：小图标（细线） */
  export const iconArrowRight: NekoIconDef
  /** arrow-right：入口图标（还没有剪纸层，照旧画细线） */
  export const iconArrowRightEntry: NekoIconDef
  /** refresh：小图标（细线） */
  export const iconRefresh: NekoIconDef
  /** refresh：入口图标（还没有剪纸层，照旧画细线） */
  export const iconRefreshEntry: NekoIconDef
  /** refresh-all：小图标（细线） */
  export const iconRefreshAll: NekoIconDef
  /** refresh-all：入口图标（还没有剪纸层，照旧画细线） */
  export const iconRefreshAllEntry: NekoIconDef
  /** update：小图标（细线） */
  export const iconUpdate: NekoIconDef
  /** update：入口图标（还没有剪纸层，照旧画细线） */
  export const iconUpdateEntry: NekoIconDef
  /** undo：小图标（细线） */
  export const iconUndo: NekoIconDef
  /** undo：入口图标（还没有剪纸层，照旧画细线） */
  export const iconUndoEntry: NekoIconDef
  /** upload：小图标（细线） */
  export const iconUpload: NekoIconDef
  /** upload：入口图标（还没有剪纸层，照旧画细线） */
  export const iconUploadEntry: NekoIconDef
  /** download：小图标（细线） */
  export const iconDownload: NekoIconDef
  /** download：入口图标（还没有剪纸层，照旧画细线） */
  export const iconDownloadEntry: NekoIconDef
  /** import：小图标（细线） */
  export const iconImport: NekoIconDef
  /** import：入口图标（有剪纸层） */
  export const iconImportEntry: NekoIconDef
  /** copy：小图标（细线） */
  export const iconCopy: NekoIconDef
  /** copy：入口图标（还没有剪纸层，照旧画细线） */
  export const iconCopyEntry: NekoIconDef
  /** save：小图标（细线） */
  export const iconSave: NekoIconDef
  /** save：入口图标（还没有剪纸层，照旧画细线） */
  export const iconSaveEntry: NekoIconDef
  /** filter：小图标（细线） */
  export const iconFilter: NekoIconDef
  /** filter：入口图标（还没有剪纸层，照旧画细线） */
  export const iconFilterEntry: NekoIconDef
  /** list：小图标（细线） */
  export const iconList: NekoIconDef
  /** list：入口图标（有剪纸层） */
  export const iconListEntry: NekoIconDef
  /** grip：小图标（细线） */
  export const iconGrip: NekoIconDef
  /** grip：入口图标（还没有剪纸层，照旧画细线） */
  export const iconGripEntry: NekoIconDef
  /** pin：小图标（细线） */
  export const iconPin: NekoIconDef
  /** pin：入口图标（还没有剪纸层，照旧画细线） */
  export const iconPinEntry: NekoIconDef
  /** expand：小图标（细线） */
  export const iconExpand: NekoIconDef
  /** expand：入口图标（还没有剪纸层，照旧画细线） */
  export const iconExpandEntry: NekoIconDef
  /** shrink：小图标（细线） */
  export const iconShrink: NekoIconDef
  /** shrink：入口图标（还没有剪纸层，照旧画细线） */
  export const iconShrinkEntry: NekoIconDef
  /** zoom-in：小图标（细线） */
  export const iconZoomIn: NekoIconDef
  /** zoom-in：入口图标（还没有剪纸层，照旧画细线） */
  export const iconZoomInEntry: NekoIconDef
  /** zoom-out：小图标（细线） */
  export const iconZoomOut: NekoIconDef
  /** zoom-out：入口图标（还没有剪纸层，照旧画细线） */
  export const iconZoomOutEntry: NekoIconDef
  /** target：小图标（细线） */
  export const iconTarget: NekoIconDef
  /** target：入口图标（还没有剪纸层，照旧画细线） */
  export const iconTargetEntry: NekoIconDef
  /** file：小图标（细线） */
  export const iconFile: NekoIconDef
  /** file：入口图标（有剪纸层） */
  export const iconFileEntry: NekoIconDef
  /** file-pdf：小图标（细线） */
  export const iconFilePdf: NekoIconDef
  /** file-pdf：入口图标（还没有剪纸层，照旧画细线） */
  export const iconFilePdfEntry: NekoIconDef
  /** file-doc：小图标（细线） */
  export const iconFileDoc: NekoIconDef
  /** file-doc：入口图标（还没有剪纸层，照旧画细线） */
  export const iconFileDocEntry: NekoIconDef
  /** file-sheet：小图标（细线） */
  export const iconFileSheet: NekoIconDef
  /** file-sheet：入口图标（还没有剪纸层，照旧画细线） */
  export const iconFileSheetEntry: NekoIconDef
  /** file-slides：小图标（细线） */
  export const iconFileSlides: NekoIconDef
  /** file-slides：入口图标（还没有剪纸层，照旧画细线） */
  export const iconFileSlidesEntry: NekoIconDef
  /** file-code：小图标（细线） */
  export const iconFileCode: NekoIconDef
  /** file-code：入口图标（还没有剪纸层，照旧画细线） */
  export const iconFileCodeEntry: NekoIconDef
  /** file-text：小图标（细线） */
  export const iconFileText: NekoIconDef
  /** file-text：入口图标（还没有剪纸层，照旧画细线） */
  export const iconFileTextEntry: NekoIconDef
  /** archive：小图标（细线） */
  export const iconArchive: NekoIconDef
  /** archive：入口图标（还没有剪纸层，照旧画细线） */
  export const iconArchiveEntry: NekoIconDef
  /** folder：小图标（细线） */
  export const iconFolder: NekoIconDef
  /** folder：入口图标（有剪纸层） */
  export const iconFolderEntry: NekoIconDef
  /** folder-plus：小图标（细线） */
  export const iconFolderPlus: NekoIconDef
  /** folder-plus：入口图标（有剪纸层） */
  export const iconFolderPlusEntry: NekoIconDef
  /** media-play：小图标（细线） */
  export const iconMediaPlay: NekoIconDef
  /** media-play：入口图标（还没有剪纸层，照旧画细线） */
  export const iconMediaPlayEntry: NekoIconDef
  /** media-pause：小图标（细线） */
  export const iconMediaPause: NekoIconDef
  /** media-pause：入口图标（还没有剪纸层，照旧画细线） */
  export const iconMediaPauseEntry: NekoIconDef
  /** media-stop：小图标（细线） */
  export const iconMediaStop: NekoIconDef
  /** media-stop：入口图标（还没有剪纸层，照旧画细线） */
  export const iconMediaStopEntry: NekoIconDef
  /** media-next：小图标（细线） */
  export const iconMediaNext: NekoIconDef
  /** media-next：入口图标（还没有剪纸层，照旧画细线） */
  export const iconMediaNextEntry: NekoIconDef
  /** media-prev：小图标（细线） */
  export const iconMediaPrev: NekoIconDef
  /** media-prev：入口图标（还没有剪纸层，照旧画细线） */
  export const iconMediaPrevEntry: NekoIconDef
  /** win-min：小图标（细线） */
  export const iconWinMin: NekoIconDef
  /** win-min：入口图标（还没有剪纸层，照旧画细线） */
  export const iconWinMinEntry: NekoIconDef
  /** win-max：小图标（细线） */
  export const iconWinMax: NekoIconDef
  /** win-max：入口图标（还没有剪纸层，照旧画细线） */
  export const iconWinMaxEntry: NekoIconDef
  /** win-restore：小图标（细线） */
  export const iconWinRestore: NekoIconDef
  /** win-restore：入口图标（还没有剪纸层，照旧画细线） */
  export const iconWinRestoreEntry: NekoIconDef
  /** spinner：小图标（细线） */
  export const iconSpinner: NekoIconDef
  /** spinner：入口图标（还没有剪纸层，照旧画细线） */
  export const iconSpinnerEntry: NekoIconDef
  /** warning：小图标（细线） */
  export const iconWarning: NekoIconDef
  /** warning：入口图标（有剪纸层） */
  export const iconWarningEntry: NekoIconDef
  /** x-circle：小图标（细线） */
  export const iconXCircle: NekoIconDef
  /** x-circle：入口图标（还没有剪纸层，照旧画细线） */
  export const iconXCircleEntry: NekoIconDef
  /** check-circle：小图标（细线） */
  export const iconCheckCircle: NekoIconDef
  /** check-circle：入口图标（还没有剪纸层，照旧画细线） */
  export const iconCheckCircleEntry: NekoIconDef
  /** help：小图标（细线） */
  export const iconHelp: NekoIconDef
  /** help：入口图标（还没有剪纸层，照旧画细线） */
  export const iconHelpEntry: NekoIconDef
  /** clock：小图标（细线） */
  export const iconClock: NekoIconDef
  /** clock：入口图标（有剪纸层） */
  export const iconClockEntry: NekoIconDef
  /** calendar：小图标（细线） */
  export const iconCalendar: NekoIconDef
  /** calendar：入口图标（有剪纸层） */
  export const iconCalendarEntry: NekoIconDef
  /** heart：小图标（细线） */
  export const iconHeart: NekoIconDef
  /** heart：入口图标（有剪纸层） */
  export const iconHeartEntry: NekoIconDef
  /** logs：小图标（细线） */
  export const iconLogs: NekoIconDef
  /** logs：入口图标（有剪纸层） */
  export const iconLogsEntry: NekoIconDef
  /** panel：小图标（细线） */
  export const iconPanel: NekoIconDef
  /** panel：入口图标（有剪纸层） */
  export const iconPanelEntry: NekoIconDef
  /** wrench：小图标（细线） */
  export const iconWrench: NekoIconDef
  /** wrench：入口图标（有剪纸层） */
  export const iconWrenchEntry: NekoIconDef
  /** power：小图标（细线） */
  export const iconPower: NekoIconDef
  /** power：入口图标（有剪纸层） */
  export const iconPowerEntry: NekoIconDef
  /** box：小图标（细线） */
  export const iconBox: NekoIconDef
  /** box：入口图标（有剪纸层） */
  export const iconBoxEntry: NekoIconDef
  /** cart：小图标（细线） */
  export const iconCart: NekoIconDef
  /** cart：入口图标（有剪纸层） */
  export const iconCartEntry: NekoIconDef
  /** stack：小图标（细线） */
  export const iconStack: NekoIconDef
  /** stack：入口图标（有剪纸层） */
  export const iconStackEntry: NekoIconDef
  /** coin：小图标（细线） */
  export const iconCoin: NekoIconDef
  /** coin：入口图标（有剪纸层） */
  export const iconCoinEntry: NekoIconDef
  /** chart：小图标（细线） */
  export const iconChart: NekoIconDef
  /** chart：入口图标（有剪纸层） */
  export const iconChartEntry: NekoIconDef
  /** plug：小图标（细线） */
  export const iconPlug: NekoIconDef
  /** plug：入口图标（有剪纸层） */
  export const iconPlugEntry: NekoIconDef
  /** globe：小图标（细线） */
  export const iconGlobe: NekoIconDef
  /** globe：入口图标（有剪纸层） */
  export const iconGlobeEntry: NekoIconDef
  /** send：小图标（细线） */
  export const iconSend: NekoIconDef
  /** send：入口图标（有剪纸层） */
  export const iconSendEntry: NekoIconDef
  /** image：小图标（细线） */
  export const iconImage: NekoIconDef
  /** image：入口图标（有剪纸层） */
  export const iconImageEntry: NekoIconDef
  /** camera：小图标（细线） */
  export const iconCamera: NekoIconDef
  /** camera：入口图标（有剪纸层） */
  export const iconCameraEntry: NekoIconDef
  /** video：小图标（细线） */
  export const iconVideo: NekoIconDef
  /** video：入口图标（有剪纸层） */
  export const iconVideoEntry: NekoIconDef
  /** text-size：小图标（细线） */
  export const iconTextSize: NekoIconDef
  /** text-size：入口图标（有剪纸层） */
  export const iconTextSizeEntry: NekoIconDef
  /** droplet：小图标（细线） */
  export const iconDroplet: NekoIconDef
  /** droplet：入口图标（有剪纸层） */
  export const iconDropletEntry: NekoIconDef
  /** danmaku：小图标（细线） */
  export const iconDanmaku: NekoIconDef
  /** danmaku：入口图标（有剪纸层） */
  export const iconDanmakuEntry: NekoIconDef
  /** news：小图标（细线） */
  export const iconNews: NekoIconDef
  /** news：入口图标（有剪纸层） */
  export const iconNewsEntry: NekoIconDef
  /** window：小图标（细线） */
  export const iconWindow: NekoIconDef
  /** window：入口图标（有剪纸层） */
  export const iconWindowEntry: NekoIconDef
  /** cup：小图标（细线） */
  export const iconCup: NekoIconDef
  /** cup：入口图标（有剪纸层） */
  export const iconCupEntry: NekoIconDef
  /** theater：小图标（细线） */
  export const iconTheater: NekoIconDef
  /** theater：入口图标（有剪纸层） */
  export const iconTheaterEntry: NekoIconDef
  /** home：小图标（细线） */
  export const iconHome: NekoIconDef
  /** home：入口图标（有剪纸层） */
  export const iconHomeEntry: NekoIconDef
  /** safe：小图标（细线） */
  export const iconSafe: NekoIconDef
  /** safe：入口图标（有剪纸层） */
  export const iconSafeEntry: NekoIconDef
  /** id-card：小图标（细线） */
  export const iconIdCard: NekoIconDef
  /** id-card：入口图标（有剪纸层） */
  export const iconIdCardEntry: NekoIconDef
  /** cloud：小图标（细线） */
  export const iconCloud: NekoIconDef
  /** cloud：入口图标（有剪纸层） */
  export const iconCloudEntry: NekoIconDef
  /** cloud-off：小图标（细线） */
  export const iconCloudOff: NekoIconDef
  /** cloud-off：入口图标（有剪纸层） */
  export const iconCloudOffEntry: NekoIconDef
  /** cloud-alert：小图标（细线） */
  export const iconCloudAlert: NekoIconDef
  /** cloud-alert：入口图标（有剪纸层） */
  export const iconCloudAlertEntry: NekoIconDef
  /** users：小图标（细线） */
  export const iconUsers: NekoIconDef
  /** users：入口图标（有剪纸层） */
  export const iconUsersEntry: NekoIconDef
  /** motion：小图标（细线） */
  export const iconMotion: NekoIconDef
  /** motion：入口图标（有剪纸层） */
  export const iconMotionEntry: NekoIconDef
  /** smile：小图标（细线） */
  export const iconSmile: NekoIconDef
  /** smile：入口图标（有剪纸层） */
  export const iconSmileEntry: NekoIconDef
  /** touch：小图标（细线） */
  export const iconTouch: NekoIconDef
  /** touch：入口图标（有剪纸层） */
  export const iconTouchEntry: NekoIconDef
  /** bell：小图标（细线） */
  export const iconBell: NekoIconDef
  /** bell：入口图标（有剪纸层） */
  export const iconBellEntry: NekoIconDef
  /** question：小图标（细线） */
  export const iconQuestion: NekoIconDef
  /** question：入口图标（还没有剪纸层，照旧画细线） */
  export const iconQuestionEntry: NekoIconDef
  /** exclaim：小图标（细线） */
  export const iconExclaim: NekoIconDef
  /** exclaim：入口图标（还没有剪纸层，照旧画细线） */
  export const iconExclaimEntry: NekoIconDef
  /** terminal：小图标（细线） */
  export const iconTerminal: NekoIconDef
  /** terminal：入口图标（还没有剪纸层，照旧画细线） */
  export const iconTerminalEntry: NekoIconDef
  /** diff：小图标（细线） */
  export const iconDiff: NekoIconDef
  /** diff：入口图标（还没有剪纸层，照旧画细线） */
  export const iconDiffEntry: NekoIconDef
  /** think：小图标（细线） */
  export const iconThink: NekoIconDef
  /** think：入口图标（还没有剪纸层，照旧画细线） */
  export const iconThinkEntry: NekoIconDef
  /** tag：小图标（细线） */
  export const iconTag: NekoIconDef
  /** tag：入口图标（还没有剪纸层，照旧画细线） */
  export const iconTagEntry: NekoIconDef
}
