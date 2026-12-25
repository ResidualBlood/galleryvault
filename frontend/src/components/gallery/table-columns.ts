export type TableAlign = "start" | "center" | "end";
export type SortDirection = "asc" | "desc";

export interface TableColumn {
  key: string;
  labelKey: string;
  width?: number;
  minWidth?: number;
  flex?: number;
  align: TableAlign;
  sortKey?: "title" | "posted_at" | "page_count" | "file_size" | "rating" | "id";
  defaultDirection?: SortDirection;
  hideBelow?: number;
  priority: number;
  pinned?: boolean;
}

export interface SortState {
  key: string;
  direction: SortDirection;
}

const NUMERIC_COLUMNS = new Set(["page_count", "file_size", "rating", "posted_at", "id"]);

function column(key: string, labelKey: string, extra: Partial<TableColumn> = {}): TableColumn {
  return { key, labelKey, align: "start", priority: 50, ...extra };
}

export const LOCAL_TABLE_COLUMNS: readonly TableColumn[] = [
  column("selection", "select", { width: 40, align: "center", priority: 65 }),
  column("cover", "cover", { width: 56, align: "center", priority: 100, pinned: true }),
  column("title", "title", {
    minWidth: 160,
    flex: 1,
    priority: 100,
    pinned: true,
    sortKey: "title",
    defaultDirection: "asc",
  }),
  column("category", "category", { width: 96, hideBelow: 520, priority: 20 }),
  column("tags", "tags", { minWidth: 270, flex: 0.8, hideBelow: 640, priority: 15 }),
  column("uploader", "uploader", { width: 120, hideBelow: 1000, priority: 5 }),
  column("pages", "pages", {
    width: 64,
    align: "end",
    priority: 70,
    sortKey: "page_count",
    defaultDirection: "desc",
  }),
  column("size", "size", {
    width: 80,
    align: "end",
    hideBelow: 720,
    priority: 30,
    sortKey: "file_size",
    defaultDirection: "desc",
  }),
  column("rating", "rating", {
    width: 80,
    hideBelow: 720,
    priority: 30,
    sortKey: "rating",
    defaultDirection: "desc",
  }),
  column("posted", "posted", {
    width: 100,
    align: "end",
    hideBelow: 950,
    priority: 10,
    sortKey: "posted_at",
    defaultDirection: "desc",
  }),
  column("progress", "progress", { width: 64, align: "end", hideBelow: 720, priority: 40 }),
  column("status", "status", { width: 72, align: "center", hideBelow: 720, priority: 50 }),
  column("actions", "actions", { width: 72, align: "end", priority: 65 }),
];

export const BROWSE_TABLE_COLUMNS: readonly TableColumn[] = LOCAL_TABLE_COLUMNS.filter(
  (entry) => entry.key !== "selection" && entry.key !== "actions",
);

export function columnMinWidth(entry: TableColumn): number {
  return entry.width ?? entry.minWidth ?? 80;
}

export function tableMinWidth(columns: readonly TableColumn[]): number {
  return columns.reduce((total, entry) => total + columnMinWidth(entry), 0);
}

export function visibleColumns(
  columns: readonly TableColumn[],
  width: number,
): TableColumn[] {
  if (!Number.isFinite(width) || width <= 0) {
    return columns.filter((entry) => entry.hideBelow === undefined);
  }
  let visible = columns.filter((entry) => entry.hideBelow === undefined || width >= entry.hideBelow);
  while (visible.length > 1 && tableMinWidth(visible) > width) {
    const removable = visible
      .filter((entry) => !entry.pinned)
      .sort((a, b) => a.priority - b.priority);
    if (!removable.length) break;
    visible = visible.filter((entry) => entry !== removable[0]);
  }
  return visible;
}

export function columnTemplate(columns: readonly TableColumn[]): string {
  if (!columns.length) return "minmax(0, 1fr)";
  return columns
    .map((entry) => {
      if (entry.width !== undefined) return `${entry.width}px`;
      return `minmax(${entry.minWidth ?? 80}px, ${entry.flex ?? 1}fr)`;
    })
    .join(" ");
}

function isNumericColumn(entry: TableColumn): boolean {
  return entry.sortKey !== undefined && NUMERIC_COLUMNS.has(entry.sortKey);
}

export function nextSortDirection(
  entry: TableColumn,
  current: SortState | null | undefined,
): SortDirection {
  if (current && current.key === entry.key) {
    return current.direction === "asc" ? "desc" : "asc";
  }
  if (entry.defaultDirection) return entry.defaultDirection;
  return isNumericColumn(entry) ? "desc" : "asc";
}

export function orderByFor(entry: TableColumn, direction: SortDirection): string | null {
  if (!entry.sortKey) return null;
  return `${entry.sortKey}_${direction}`;
}

export function sortAriaState(
  entry: TableColumn,
  current: SortState | null | undefined,
): "ascending" | "descending" | "none" {
  if (!current || current.key !== entry.key) return "none";
  return current.direction === "asc" ? "ascending" : "descending";
}
