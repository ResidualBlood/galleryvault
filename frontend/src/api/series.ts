import { request } from "./client";
import { downloadSelectedFavoritesEp } from "./favorites";
import {
  addSeriesCloudItemsEp,
  addSeriesItemsEp,
  createSeriesEp,
  deleteSeriesEp,
  deleteSeriesTombstoneEp,
  patchSeriesEp,
  rebuildSeriesEp,
  removeSeriesCloudItemsEp,
  removeSeriesItemsEp,
  seriesCloudCandidatesEp,
  seriesDetailEp,
  seriesEp,
  seriesTombstonesEp,
} from "./library";

export type SeriesCategory = "comics" | "other" | "all";
export type SeriesSort = "updated" | "count" | "name";

export interface SeriesTag {
  namespace: string;
  name: string;
  display?: string | null;
}

export interface SeriesMember {
  id: number | null;
  gallery_id: number | null;
  is_local: boolean;
  gid: number | null;
  token: string | null;
  favcat?: number | null;
  url?: string | null;
  title: string;
  category?: string | null;
  page_count?: number;
  posted_at?: string | null;
  cover_url?: string | null;
  source?: "auto" | "manual" | string | null;
  tags?: SeriesTag[];
  tag_count?: number;
}

export interface SeriesSummary {
  id: number;
  name: string;
  match_key?: string | null;
  name_manual?: boolean | null;
  author?: string | null;
  count: number;
  local_count?: number;
  cloud_count?: number;
  cover_url?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export function seriesLabel(series: Pick<SeriesSummary, "name" | "author">): string {
  return series.author ? `${series.name} · ${series.author}` : series.name;
}

export interface SeriesDetail extends SeriesSummary {
  total: number;
  page: number;
  page_size: number;
  galleries: SeriesMember[];
}

export interface SeriesPage {
  items: SeriesSummary[];
  total: number;
  page: number;
  page_size: number;
}

export interface SeriesCloudCandidate {
  gid: number;
  title?: string | null;
  thumb?: string | null;
  token?: string | null;
  favcat?: number | null;
}

export interface SeriesQuery {
  page?: number;
  page_size?: number;
  q?: string;
  category?: SeriesCategory;
  sort?: SeriesSort;
}

export interface SeriesDetailQuery {
  page?: number;
  page_size?: number;
  tags_limit?: number;
}

export interface AddSeriesCloudResult {
  id: number;
  added_local?: number;
  added_cloud?: number;
  skipped?: number;
}

export interface RemoveSeriesResult {
  id: number;
  removed?: number;
}

export function withId<M extends "GET" | "POST" | "PATCH" | "DELETE">(
  endpoint: { method: M; path: string },
  id: number,
): { method: M; path: string } {
  return { method: endpoint.method, path: endpoint.path.replace("{id}", String(id)) };
}

export function fetchSeries(
  query: SeriesQuery = {},
  signal?: AbortSignal,
): Promise<SeriesPage> {
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.page_size ?? 25));
  if (query.q && query.q.trim()) params.set("q", query.q.trim());
  if (query.category) params.set("category", query.category);
  if (query.sort) params.set("sort", query.sort);
  return request<SeriesPage>({ method: seriesEp.method, path: `${seriesEp.path}?${params}` }, { signal });
}

export function fetchSeriesDetail(
  id: number,
  query: SeriesDetailQuery = {},
  signal?: AbortSignal,
): Promise<SeriesDetail> {
  const endpoint = withId(seriesDetailEp, id);
  const params = new URLSearchParams();
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.page_size ?? 24));
  if (query.tags_limit !== undefined) params.set("tags_limit", String(query.tags_limit));
  return request<SeriesDetail>(
    { method: endpoint.method, path: `${endpoint.path}?${params}` },
    { signal },
  );
}

export function createSeries(name: string, signal?: AbortSignal): Promise<SeriesSummary> {
  return request<SeriesSummary>(createSeriesEp, { body: { name }, signal });
}

export function renameSeries(
  id: number,
  name: string,
  signal?: AbortSignal,
): Promise<{ id: number; name: string; name_manual?: boolean }> {
  return request<{ id: number; name: string; name_manual?: boolean }>(
    withId(patchSeriesEp, id),
    { body: { name }, signal },
  );
}

export interface SeriesTombstone {
  id: number;
  match_key: string;
  member_gids: number[];
  deleted_at: string;
}

export interface DeleteSeriesResult {
  deleted?: boolean;
  tombstoned?: boolean;
}

export interface RebuildSeriesResult {
  created?: number;
  merged?: number;
  kept_manual?: number;
  skipped_tombstoned?: number;
  blocked_by_author?: number;
}

export function deleteSeries(id: number, signal?: AbortSignal): Promise<DeleteSeriesResult> {
  return request<DeleteSeriesResult>(withId(deleteSeriesEp, id), { signal });
}

export function rebuildSeries(signal?: AbortSignal): Promise<RebuildSeriesResult> {
  return request<RebuildSeriesResult>(rebuildSeriesEp, { signal });
}

export function fetchSeriesTombstones(signal?: AbortSignal): Promise<SeriesTombstone[]> {
  return request<SeriesTombstone[]>(seriesTombstonesEp, { signal });
}

export function revokeSeriesTombstone(
  id: number,
  signal?: AbortSignal,
): Promise<{ deleted: boolean; id: number }> {
  return request<{ deleted: boolean; id: number }>(withId(deleteSeriesTombstoneEp, id), {
    signal,
  });
}

export async function fetchSeriesCloudCandidates(
  id: number,
  q = "",
  signal?: AbortSignal,
): Promise<SeriesCloudCandidate[]> {
  const endpoint = withId(seriesCloudCandidatesEp, id);
  const path = q ? `${endpoint.path}?${new URLSearchParams({ q })}` : endpoint.path;
  const data = await request<{ items?: SeriesCloudCandidate[] }>(
    { method: endpoint.method, path },
    { signal },
  );
  return Array.isArray(data?.items) ? data.items : [];
}

export function addSeriesCloudItems(
  id: number,
  gids: number[],
  signal?: AbortSignal,
): Promise<AddSeriesCloudResult> {
  return request<AddSeriesCloudResult>(withId(addSeriesCloudItemsEp, id), {
    body: { gids },
    signal,
  });
}

export function removeSeriesCloudItems(
  id: number,
  gids: number[],
  signal?: AbortSignal,
): Promise<RemoveSeriesResult> {
  return request<RemoveSeriesResult>(withId(removeSeriesCloudItemsEp, id), {
    body: { gids },
    signal,
  });
}

export function removeSeriesItems(
  id: number,
  galleryIds: number[],
  gids: number[] = [],
  signal?: AbortSignal,
): Promise<RemoveSeriesResult> {
  return request<RemoveSeriesResult>(withId(removeSeriesItemsEp, id), {
    body: { gallery_ids: galleryIds, gids },
    signal,
  });
}

export function addSeriesItems(
  id: number,
  galleryIds: number[],
  signal?: AbortSignal,
): Promise<{ id: number; added: number }> {
  return request<{ id: number; added: number }>(withId(addSeriesItemsEp, id), {
    body: { gallery_ids: galleryIds },
    signal,
  });
}

export interface DownloadSelectedResult {
  queued?: number;
  skipped?: number;
}

export function downloadSelectedFavorites(
  favcat: number,
  gids: number[],
  options: { quality?: "original"; archive?: boolean } = {},
  signal?: AbortSignal,
): Promise<DownloadSelectedResult> {
  return request<DownloadSelectedResult>(downloadSelectedFavoritesEp, {
    body: { favcat, gids, ...options },
    signal,
  });
}
