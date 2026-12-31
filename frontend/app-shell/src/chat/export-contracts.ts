/** Data the exporter reads from the React host. Only visible fields cross this boundary. */
export type ExportRole = 'user' | 'assistant' | 'system' | 'tool';
export type ExportReaction = { author: string; emoji: string };
export type LinkBlock = {
    type: 'link';
    url: string;
    title?: string;
    description?: string;
    thumbnailUrl?: string;
    exportLiteral?: boolean;
};

export type ExportBlock =
    | { type: 'video'; url: string }
    | { type: 'text'; text: string; exportLiteral?: boolean }
    | { type: 'status'; text: string }
    | { type: 'image'; url: string; alt?: string; exportLiteral?: boolean }
    | { type: 'sticker'; label?: string; url: string }
    | LinkBlock
    | { type: 'buttons'; buttons: Array<{ label: string }> }
    | { type: 'html_card'; summary?: string }
    | { type: 'music_recommendation'; track?: { name?: string; artist?: string; url?: string; cover?: string } }
    | {
        type: 'proactive_recommendation';
        category: string;
        content?: { title?: string; url?: string; source?: string };
        directDelivery?: boolean;
        dismissed?: boolean;
        state?: string;
    }
    | { type: 'topic-hint' | 'audio_message' | 'task_outcome' | 'nekopower_ask' };

export interface ExportMessage {
    id: string;
    role: ExportRole;
    status?: 'sending' | 'sent' | 'streaming' | 'failed';
    author?: string;
    time?: string;
    avatarUrl?: string;
    avatarLabel?: string;
    reaction?: ExportReaction | null;
    blocks: ExportBlock[];
}

export type ExportFormat = 'markdown' | 'image';
export type ImageStyle = 'neko' | 'original' | 'poster' | 'lyrics';
export type ImageFormat = 'png' | 'jpeg' | 'webp';
export type ExportChoice<T> = { id: T; label: string };
export type FileFormat<T> = ExportChoice<T> & { extension: string; mimeType: string; quality?: number };

export interface InlineExportOptions {
    messageIds?: string[];
    format?: ExportFormat;
    imageStyle?: ImageStyle;
    imageFormat?: ImageFormat;
}

export type InlinePreview =
    | { previewKind: 'empty' }
    | { previewKind: 'document'; previewDocument: string }
    | { previewKind: 'image'; previewUrl: string };

export interface ChatExport {
    open(event?: Event): Promise<void>;
    close(): void;
    refreshMessageReaction(messageId: string): void;
    getCompactInlineOptions(): {
        formats: FileFormat<ExportFormat>[];
        imageStyles: ExportChoice<ImageStyle>[];
        imageFormats: FileFormat<ImageFormat>[];
        state: {
            exportFormat: ExportFormat;
            imageExportStyle: ImageStyle;
            imageExportFormat: ImageFormat;
            isCopying: boolean;
            isExporting: boolean;
        };
    };
    buildCompactInlinePreview(options: InlineExportOptions): Promise<InlinePreview>;
    copyCompactInlineSelection(options: InlineExportOptions): Promise<void>;
    downloadCompactInlineSelection(options: InlineExportOptions): Promise<void>;
}
