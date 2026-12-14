import { getDownloadSourceEpubUrl, novelsChaptersRetrieve, novelsSearchRetrieve } from '../generated/api/endpoints/novels/novels';
import type { ChapterCardSourceChaptersExtrasPage } from '../generated/api/model/chapterCardSourceChaptersExtrasPage';
import type { NovelCardSearchNovelsExtrasPage } from '../generated/api/model/novelCardSearchNovelsExtrasPage';
import type { NovelsChaptersRetrieveParams } from '../generated/api/model/novelsChaptersRetrieveParams';
import type { NovelsSearchRetrieveParams } from '../generated/api/model/novelsSearchRetrieveParams';
import { API_BASE_URL } from './config';

// View count reads best most-viewed first; every other sort starts ascending.
export const defaultSortOrder = (sortBy: string): 'asc' | 'desc' => (sortBy === 'popularity' ? 'desc' : 'asc');

// Only the functions with logic of their own remain here. Plain calls to the API
// are made with the generated functions directly.
export const novelService = {
  // Chapters of one source, paginated. With `around`, the page holding that chapter number is served instead of `page`.
  getNovelChapters: async (
    novelSlug: string,
    sourceSlug: string,
    page = 1,
    pageSize = 100,
    search = '',
    around?: number,
  ): Promise<ChapterCardSourceChaptersExtrasPage> => {
    const params: NovelsChaptersRetrieveParams = around === undefined
      ? { page, page_size: pageSize, search }
      : { page_size: pageSize, search, around };
    const response = await novelsChaptersRetrieve(novelSlug, sourceSlug, params);
    return response.data;
  },

  // Novel search. Empty strings and 0 are left out of the query string, as before.
  searchNovels: async (params: NovelsSearchRetrieveParams): Promise<NovelCardSearchNovelsExtrasPage> => {
    const response = await novelsSearchRetrieve({
      ...params,
      query: params.query || undefined,
      page: params.page || undefined,
      page_size: params.page_size || undefined,
      status: params.status || undefined,
      min_rating: params.min_rating || undefined,
      sort_by: params.sort_by || undefined,
      sort_order: params.sort_order || undefined,
      adult: params.adult || undefined,
    });
    return response.data;
  },

  // URL for downloading a source as EPUB once it is ready. Pass a volume to get only that volume;
  // omit it for the full novel. Used as a plain link, not via api.get. The generated builder encodes the slugs.
  getSourceEpubUrl: (novelSlug: string, sourceSlug: string, volume?: number): string =>
    `${API_BASE_URL}${getDownloadSourceEpubUrl(novelSlug, sourceSlug, { volume })}`,
};
