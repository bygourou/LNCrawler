import { queryClient, invalidateNovelQueries } from '../../queryClient';

// Lists whose cards carry `is_bookmarked` (or the library itself): their keys start with these heads.
const BOOKMARK_LIST_HEADS = ['/users/bookmarks/', '/users/library/', '/novels/search/', '/novels/home/'];

// Refresh every list that shows bookmark or library state, without a specific novel.
export const invalidateBookmarkLists = () =>
  queryClient.invalidateQueries({
    predicate: (query) => {
      const head = query.queryKey[0];
      return typeof head === 'string' && BOOKMARK_LIST_HEADS.some((prefix) => head.startsWith(prefix));
    },
  });

// A bookmark change moves the novel's own pages and every list showing its bookmark state.
export const invalidateBookmarkQueries = (novelSlug: string) => {
  void invalidateNovelQueries(novelSlug);
  void invalidateBookmarkLists();
};
