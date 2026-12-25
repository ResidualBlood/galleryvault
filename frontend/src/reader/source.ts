export type PageSourceKind = "local" | "online-direct" | "online-proxy";

export interface PageRef {
  index: number;
  url: string;
  meta?: Record<string, unknown>;
}

export interface PageProgress {
  current_page: number;
  total_pages: number;
}

export interface PageSource {
  readonly kind: PageSourceKind;
  readonly pageCount: number | null;
  page(index: number): Promise<PageRef>;
  officialUrl(): string | null;
  saveProgress?(progress: PageProgress): Promise<unknown>;
  invalidate?(index: number): void;
}

export function isOnline(source: PageSource): boolean {
  return source.kind !== "local";
}
