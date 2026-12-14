import type { LoaderFunctionArgs } from 'react-router-dom';
import { novelService } from '@services/novel.service';
import { chatRetrieve } from '../generated/api/endpoints/chat/chat';
import { getReadingList, listReadingLists } from '../generated/api/endpoints/reading-lists/reading-lists';
import { getInitialContentLanguages, getInitialLanguageFilterEnabled } from '@context/languageInitial';
import { getNovelSourcePath } from '@utils/Misc';
import { isEnumValue, parseSearchFilters } from '@utils/searchFilters';
import type { NovelChaptersResponse, NovelSearchResponse } from '@models/novels_types';
import type { Paginated } from '@models/pagination';
import type { HomePage } from '../generated/api/model/homePage';
import { getNovelDetail, novelsGalleryRetrieve, novelsHomeRetrieve } from '../generated/api/endpoints/novels/novels';
import { NovelsSearchRetrieveStatus } from '../generated/api/model/novelsSearchRetrieveStatus';
import { NovelsSearchRetrieveSortBy } from '../generated/api/model/novelsSearchRetrieveSortBy';
import type { ChatPageResponse } from '@models/chat_types';
import type { ReadingListDetail, ReadingListResponse } from '@models/readinglist_types';

// Shared with ChatPage so the loader's first page matches loadMore's pages.
export const CHAT_PAGE_SIZE = 100;

// A route loader hands its request back un-awaited so the navigation transition
// isn't blocked: the component suspends on the promise (React 19 `use`) and
// shows its Suspense fallback until it resolves. `settle` folds request errors
// into the `{ ok: false }` shape the components already handle.
export interface AsyncData<T> {
  data: Promise<T>;
}

const settle = <T>(promise: Promise<T>): Promise<{ ok: true; data: T } | { ok: false }> =>
  promise.then((data) => ({ ok: true, data })).catch(() => ({ ok: false }));

// Back/forward shows a page as it was left instead of refetching it: the last
// successful result of each loader is kept by URL, and a history navigation
// (popstate) to that URL reuses it. The promise is marked fulfilled so `use`
// reads it without suspending: the page renders at full height in the same
// commit, which is what lets the scroll restore land.
const HISTORY_CACHE_SIZE = 20;
const historyCache = new Map<string, unknown>();
let poppedUrl: string | null = null;

// Registered before createBrowserRouter's own listener (router.tsx imports this
// module first), so it is set by the time the router calls the loaders.
window.addEventListener('popstate', () => {
  const url = new URL(window.location.href);
  url.hash = '';
  poppedUrl = url.href;
  // Only for the loaders of this navigation: one that runs none (a hash-only
  // change) must not leave it set for a later link to the same URL.
  setTimeout(() => { poppedUrl = null; });
});

// The cached results carry the account's bookmarks, ratings and recommendations.
export const clearHistoryCache = () => historyCache.clear();

const fulfilled = <T>(value: T): Promise<T> =>
  Object.assign(Promise.resolve(value), { status: 'fulfilled', value });

const reuseOnHistory = <T extends { ok: boolean }>(
  request: Request,
  key: string,
  load: () => Promise<T>,
): Promise<T> => {
  const fromHistory = request.url === poppedUrl;
  poppedUrl = null;
  if (fromHistory && historyCache.has(key)) return fulfilled(historyCache.get(key) as T);
  const promise = load();
  void promise.then((result) => {
    if (!result.ok) return;
    historyCache.delete(key);
    historyCache.set(key, result);
    if (historyCache.size > HISTORY_CACHE_SIZE) historyCache.delete(historyCache.keys().next().value!);
  });
  return promise;
};

// The home payload as the generated endpoint returns it.
export type HomeData = HomePage;

export type HomeLoaderData = { ok: true; data: HomeData } | { ok: false };

// Still fires at module eval, before the i18n gate (the cold-load prefetch),
// because createBrowserRouter initializes synchronously.
export const homeLoader = ({ request }: LoaderFunctionArgs): AsyncData<HomeLoaderData> => {
  const languages = getInitialLanguageFilterEnabled() ? getInitialContentLanguages() : [];
  return {
    data: reuseOnHistory(request, `${request.url}|${languages.join(',')}`, () =>
      settle<HomeData>(novelsHomeRetrieve({ languages }).then((r) => r.data)),
    ),
  };
};

export type NovelRedirectLoaderData = { ok: true; target: string } | { ok: false };

// Resolves to the novel's suggested source page. Un-awaited like the other
// loaders, so the redirect page's skeleton shows while the lookup runs instead
// of the previous page staying on screen.
export const novelRedirectLoader = ({ params }: LoaderFunctionArgs): AsyncData<NovelRedirectLoaderData> => {
  const novelSlug = params.novelSlug;
  if (!novelSlug) return { data: Promise.resolve<NovelRedirectLoaderData>({ ok: false }) };
  const resolve = async (): Promise<NovelRedirectLoaderData> => {
    try {
      const { data: novel } = await getNovelDetail(novelSlug);
      const target = getNovelSourcePath(novel);
      return target ? { ok: true, target } : { ok: false };
    } catch {
      return { ok: false };
    }
  };
  return { data: resolve() };
};

export type ChatLoaderData = { ok: true; data: ChatPageResponse } | { ok: false };

export const chatLoader = (): AsyncData<ChatLoaderData> => ({
  data: settle(chatRetrieve({ page: 1, page_size: CHAT_PAGE_SIZE }).then((response) => response.data)),
});

export type ReadingListsLoaderData = { ok: true; data: ReadingListResponse } | { ok: false };

export const readingListsLoader = ({ request }: LoaderFunctionArgs): AsyncData<ReadingListsLoaderData> => {
  const url = new URL(request.url);
  const page = Number(url.searchParams.get('page')) || 1;
  const q = url.searchParams.get('q') || '';
  return { data: settle(listReadingLists({ page, page_size: 20, search: q || undefined }).then((response) => response.data)) };
};

export type ReadingListDetailLoaderData = { ok: true; data: ReadingListDetail } | { ok: false };

export const readingListDetailLoader = ({ params }: LoaderFunctionArgs): AsyncData<ReadingListDetailLoaderData> => {
  const listId = params.listId;
  if (!listId) return { data: Promise.resolve<ReadingListDetailLoaderData>({ ok: false }) };
  return { data: settle(getReadingList(listId).then((response) => response.data)) };
};

export type ChapterListData = NovelChaptersResponse;

export type ChapterListLoaderData = { ok: true; data: ChapterListData } | { ok: false };

export const chapterListLoader = ({ params, request }: LoaderFunctionArgs): AsyncData<ChapterListLoaderData> => {
  const { novelSlug, sourceSlug } = params;
  if (!novelSlug || !sourceSlug) return { data: Promise.resolve<ChapterListLoaderData>({ ok: false }) };
  const url = new URL(request.url);
  const page = Number(url.searchParams.get('page')) || 1;
  const pageSize = Number(url.searchParams.get('page_size')) || 100;
  const q = url.searchParams.get('q') || '';
  return {
    data: reuseOnHistory(request, request.url, () =>
      settle<ChapterListData>(novelService.getNovelChapters(novelSlug, sourceSlug, page, pageSize, q)),
    ),
  };
};

export interface GalleryImage {
  chapter_id: number;
  chapter_display_title: string;
  image_url: string;
  image_name: string;
}

export interface GalleryData extends Paginated<GalleryImage> {
  novel_id: string;
  novel_title: string;
  novel_slug: string;
  source_id: string;
  source_name: string;
  source_slug: string;
}

export type GalleryLoaderData = { ok: true; data: GalleryData } | { ok: false };

export const galleryLoader = ({ params, request }: LoaderFunctionArgs): AsyncData<GalleryLoaderData> => {
  const { novelSlug, sourceSlug } = params;
  if (!novelSlug || !sourceSlug) return { data: Promise.resolve<GalleryLoaderData>({ ok: false }) };
  const url = new URL(request.url);
  const page = Number(url.searchParams.get('page')) || 1;
  return {
    data: reuseOnHistory(request, request.url, () =>
      settle<GalleryData>(novelsGalleryRetrieve(novelSlug, sourceSlug, { page, page_size: 20 }).then((r) => r.data)),
    ),
  };
};

export interface SearchData extends NovelSearchResponse {
  tags?: string[];
  authors?: string[];
  statuses?: string[];
  languages?: string[];
}

export type SearchLoaderData = { ok: true; data: SearchData } | { ok: false };

export const searchLoader = ({ request }: LoaderFunctionArgs): AsyncData<SearchLoaderData> => {
  const sp = new URL(request.url).searchParams;
  const page = sp.get('page') ? parseInt(sp.get('page')!) : 1;
  // No language key at all means first arrival, so the stored defaults apply.
  const filters = parseSearchFilters(sp, getInitialLanguageFilterEnabled() ? getInitialContentLanguages() : []);
  return {
    data: reuseOnHistory(request, `${request.url}|${filters.language.join(',')}`, () =>
      settle<SearchData>(novelService.searchNovels({
        query: sp.get('query') || undefined,
        page,
        page_size: 24,
        tag: filters.tag,
        genre: filters.genre,
        exclude_tag: filters.exclude_tag,
        author: filters.author,
        status: filters.status !== '' && isEnumValue(Object.values(NovelsSearchRetrieveStatus), filters.status)
          ? filters.status
          : undefined,
        languages: filters.language.length > 0 ? filters.language : undefined,
        min_rating: filters.min_rating ?? undefined,
        sort_by: isEnumValue(Object.values(NovelsSearchRetrieveSortBy), filters.sort_by)
          ? filters.sort_by
          : undefined,
        sort_order: filters.sort_order as 'asc' | 'desc',
        adult: (filters.adult as 'hide' | 'show' | 'only') || undefined,
      })),
    ),
  };
};
