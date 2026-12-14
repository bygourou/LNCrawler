import { CHAPTER_PAGE_SIZE, type ChapterPageRequest } from '../reader/panels/chapterList';

// The request the chapter list page shows for its URL. The route loader and the page both build it here,
// so the prefetch and the page read the same query.
export const chapterListRequestFromUrl = (
  searchParams: URLSearchParams,
  novelSlug: string,
  sourceSlug: string,
): ChapterPageRequest => ({
  novelSlug,
  sourceSlug,
  page: Number(searchParams.get('page')) || 1,
  pageSize: Number(searchParams.get('page_size')) || CHAPTER_PAGE_SIZE,
  search: searchParams.get('q') || '',
});
