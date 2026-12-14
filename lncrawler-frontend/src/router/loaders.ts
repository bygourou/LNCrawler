import type { LoaderFunctionArgs } from 'react-router-dom';
import { chatMessagesOptions } from '@components/chat/chatQueries';
import { chapterPageOptions } from '@components/reader/panels/chapterList';
import { chapterListRequestFromUrl } from '@components/novels/chapterListRequest';
import { getGetReadingListQueryOptions, getListReadingListsQueryOptions } from '../generated/api/endpoints/reading-lists/reading-lists';
import { getInitialContentLanguages, getInitialLanguageFilterEnabled } from '@context/languageInitial';
import { isEnumValue, parseSearchFilters } from '@utils/searchFilters';
import type { NovelSearchResponse } from '@models/novels_types';
import type { NovelsSearchRetrieveParams } from '../generated/api/model/novelsSearchRetrieveParams';
import {
  getGetNovelDetailQueryOptions,
  getNovelsGalleryRetrieveQueryOptions,
  getNovelsHomeRetrieveQueryOptions,
  getNovelsSearchRetrieveQueryOptions,
} from '../generated/api/endpoints/novels/novels';
import { queryClient } from '../queryClient';
import { NovelsSearchRetrieveStatus } from '../generated/api/model/novelsSearchRetrieveStatus';
import { NovelsSearchRetrieveSortBy } from '../generated/api/model/novelsSearchRetrieveSortBy';

// Still fires at module eval, before the i18n gate (the cold-load prefetch),
// because createBrowserRouter initializes synchronously. HomePage reads the same query key.
export const homeLoader = () => {
  const languages = getInitialLanguageFilterEnabled() ? getInitialContentLanguages() : [];
  void queryClient.prefetchQuery(getNovelsHomeRetrieveQueryOptions({ languages }));
  return null;
};

// Starts the novel detail fetch without awaiting it: the redirect page reads the same
// query with useSuspenseQuery, so navigation stays immediate and the page suspends.
export const novelRedirectLoader = ({ params }: LoaderFunctionArgs) => {
  if (params.novelSlug) void queryClient.prefetchQuery(getGetNovelDetailQueryOptions(params.novelSlug));
  return null;
};

// ChatPage reads the list with useSuspenseInfiniteQuery: the loader only starts the fetch.
export const chatLoader = () => {
  void queryClient.prefetchInfiniteQuery(chatMessagesOptions());
  return null;
};

// The reading-list pages read these queries with useSuspenseQuery: the loader only starts the fetch.
export const readingListsLoader = ({ request }: LoaderFunctionArgs) => {
  const url = new URL(request.url);
  const page = Number(url.searchParams.get('page')) || 1;
  const q = url.searchParams.get('q') || '';
  void queryClient.prefetchQuery(getListReadingListsQueryOptions({ page, page_size: 20, search: q || undefined }));
  return null;
};

export const readingListDetailLoader = ({ params }: LoaderFunctionArgs) => {
  if (params.listId) void queryClient.prefetchQuery(getGetReadingListQueryOptions(params.listId));
  return null;
};

// ChapterList reads this query with useSuspenseQuery: the loader only starts the fetch (the reader shares the key).
export const chapterListLoader = ({ params, request }: LoaderFunctionArgs) => {
  const { novelSlug, sourceSlug } = params;
  if (novelSlug && sourceSlug) {
    void queryClient.prefetchQuery(chapterPageOptions(chapterListRequestFromUrl(new URL(request.url).searchParams, novelSlug, sourceSlug)));
  }
  return null;
};

export interface GalleryImage {
  chapter_id: number;
  chapter_display_title: string;
  image_url: string;
  image_name: string;
}

export const galleryLoader = ({ params, request }: LoaderFunctionArgs) => {
  const { novelSlug, sourceSlug } = params;
  if (!novelSlug || !sourceSlug) return null;
  const page = Number(new URL(request.url).searchParams.get('page')) || 1;
  void queryClient.prefetchQuery(getNovelsGalleryRetrieveQueryOptions(novelSlug, sourceSlug, { page, page_size: 20 }));
  return null;
};

export interface SearchData extends NovelSearchResponse {
  tags?: string[];
  authors?: string[];
  statuses?: string[];
  languages?: string[];
}

// The search request for a URL. SearchPage builds the same request from its URL, so both read one query key.
export const searchRequestFromUrl = (sp: URLSearchParams, defaultLanguages: string[]): NovelsSearchRetrieveParams => {
  const page = sp.get('page') ? parseInt(sp.get('page')!) : 1;
  const filters = parseSearchFilters(sp, defaultLanguages);
  return {
    query: sp.get('query') || undefined,
    page: page || undefined,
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
    sort_order: (filters.sort_order || undefined) as 'asc' | 'desc' | undefined,
    adult: (filters.adult as 'hide' | 'show' | 'only') || undefined,
  };
};

// No language key at all means first arrival, so the stored defaults apply.
export const searchLoader = ({ request }: LoaderFunctionArgs) => {
  const defaultLanguages = getInitialLanguageFilterEnabled() ? getInitialContentLanguages() : [];
  const params = searchRequestFromUrl(new URL(request.url).searchParams, defaultLanguages);
  void queryClient.prefetchQuery(getNovelsSearchRetrieveQueryOptions(params));
  return null;
};
