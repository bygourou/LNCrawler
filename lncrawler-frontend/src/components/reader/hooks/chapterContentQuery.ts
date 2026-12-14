import type { QueryClient } from '@tanstack/react-query';
import { getNovelsChapterRetrieveQueryOptions, type NovelsChapterRetrieveQueryResult } from '../../../generated/api/endpoints/novels/novels';
import { isChapterOfNovel, withCommentAdded } from './chapterComments';

// Chapter content stays in the query cache for the whole visit: a chapter read or preloaded again shows at once.
// Comment counts are kept current by bumpChapterCommentCount, so nothing needs a refetch.
export const chapterContentOptions = (novelSlug: string, sourceSlug: string, chapterNumber: number) =>
  getNovelsChapterRetrieveQueryOptions(novelSlug, sourceSlug, chapterNumber, { query: { staleTime: Infinity } });

// Every cached chapter query has a key under /novels/…/chapter/<n>/
const isChapterContentKey = (queryKey: readonly unknown[]): boolean =>
  typeof queryKey[0] === 'string' && queryKey[0].startsWith('/novels/') && queryKey[0].includes('/chapter/');

// Counts one more comment on every cached copy of this chapter number, in every source of the novel.
// Used by the comments agent after a comment is posted: the reader's chapter query re-renders with the new count.
export function bumpChapterCommentCount(queryClient: QueryClient, novelSlug: string, chapterNumber: number): void {
  queryClient.setQueriesData<NovelsChapterRetrieveQueryResult>(
    { predicate: (query) => isChapterContentKey(query.queryKey) },
    (cached) => (cached && isChapterOfNovel(cached.data, novelSlug, chapterNumber)
      ? { ...cached, data: withCommentAdded(cached.data) }
      : cached),
  );
}
