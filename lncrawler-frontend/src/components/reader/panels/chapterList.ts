import { queryOptions, type QueryClient } from '@tanstack/react-query';
import type { NovelChaptersResponse } from '@models/novels_types';
import { novelService } from '@services/novel.service';
import type { ApiError } from '@services/api';

// Every request uses this size: a row's index gives its page and its place in it.
// The backend caps page_size at 500 for the chapters endpoint.
export const CHAPTER_PAGE_SIZE = 100;

// A chapter list answer older than this is fetched again on the next open
export const CHAPTER_LIST_STALE_MS = 10 * 60_000;

// One request for the chapter list: a page by number, or the page holding a chapter number (`around`)
export interface ChapterPageRequest {
  novelSlug: string;
  sourceSlug: string;
  page?: number;
  around?: number;
  search?: string;
  // The chapter list lets its reader choose the size; the reader itself always uses CHAPTER_PAGE_SIZE.
  pageSize?: number;
}

// Key of one request. The service-name prefix keeps it apart from the generated keys, and marks a 404 per source.
export const chapterPageKey = ({ novelSlug, sourceSlug, page, around, search, pageSize }: ChapterPageRequest) =>
  ['novelService.getNovelChapters', novelSlug, sourceSlug, page ?? null, search?.trim() ?? '', around ?? null, pageSize ?? CHAPTER_PAGE_SIZE] as const;

const fetchChapterPage = ({ novelSlug, sourceSlug, page, around, search, pageSize }: ChapterPageRequest) =>
  novelService.getNovelChapters(novelSlug, sourceSlug, page, pageSize ?? CHAPTER_PAGE_SIZE, search, around);

// The query of one request: the reader and the list share it, so a list reopened in time sends no request
export const chapterPageOptions = (request: ChapterPageRequest) => queryOptions({
  queryKey: chapterPageKey(request),
  queryFn: () => fetchChapterPage(request),
  staleTime: CHAPTER_LIST_STALE_MS,
  gcTime: CHAPTER_LIST_STALE_MS,
});

// Loads one request through the query cache: a fresh answer is returned from it
export async function loadChapterPage(queryClient: QueryClient, request: ChapterPageRequest): Promise<NovelChaptersResponse> {
  try {
    const data = await queryClient.fetchQuery(chapterPageOptions(request));
    // An `around` answer is also the unfiltered page it names, so paging to that page sends no request
    if (request.around !== undefined) {
      queryClient.setQueryData(chapterPageKey({ ...request, page: data.page, search: '', around: undefined }), data);
    }
    return data;
  } catch (error) {
    // A page past the end is a 404 now: the list has shrunk, so every stored page of the source is stale
    if ((error as ApiError | undefined)?.response?.status === 404) {
      void queryClient.invalidateQueries({ queryKey: ['novelService.getNovelChapters', request.novelSlug, request.sourceSlug] });
    }
    throw error;
  }
}

// The answer stored for a request while it is fresh; never sends a request
export function peekChapterPage(queryClient: QueryClient, request: ChapterPageRequest): NovelChaptersResponse | undefined {
  const state = queryClient.getQueryState<NovelChaptersResponse>(chapterPageKey(request));
  if (!state?.data || state.isInvalidated || Date.now() - state.dataUpdatedAt >= CHAPTER_LIST_STALE_MS) return undefined;
  return state.data;
}

// Index of a chapter in the unfiltered list, from the page that holds it; null when it is not in that page
export function chapterIndex(page: NovelChaptersResponse, chapterId: number): number | null {
  const offset = page.results.findIndex((chapter) => chapter.chapter_id === chapterId);
  return offset === -1 ? null : (page.page - 1) * CHAPTER_PAGE_SIZE + offset;
}

// The pages (1-based, inclusive) covering rows [start, end) clamped to [0, count); [1, 0] when there is nothing to load
export function pageRange(start: number, end: number, count: number): [first: number, last: number] {
  const from = Math.max(0, start);
  const to = Math.min(end, count);
  if (count === 0 || from >= to) return [1, 0];
  return [Math.floor(from / CHAPTER_PAGE_SIZE) + 1, Math.floor((to - 1) / CHAPTER_PAGE_SIZE) + 1];
}
