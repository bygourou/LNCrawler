import { useMemo } from 'react';
import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query';
import type { Comment, CommentFormData } from '@models/comments_types';
import {
  getNovelsChapterCommentsRetrieveInfiniteQueryOptions,
  getNovelsCommentsRetrieveInfiniteQueryOptions,
  useNovelsChapterCommentsAddCreate,
  useNovelsCommentsAddCreate,
} from '../../generated/api/endpoints/novels/novels';
import { nextPageOf } from '@utils/nextPage';
import { insertReply, replaceComment, toCommentThread } from './commentTree';
import type { CommentTarget } from './comments';

export interface CommentsView {
  roots: Comment[];
  loading: boolean;
  // The load's error: the list is not shown, and only while nothing is loaded for the target
  error: unknown;
  // Sends the comments again after a failure
  retry: () => void;
  // Whether a further page of roots exists, and loading it appends it
  hasMore: boolean;
  loadingMore: boolean;
  loadMore: () => void;
  post: (data: CommentFormData) => Promise<Comment>;
  update: (comment: Comment) => void;
}

const NO_ROOTS: Comment[] = [];
const COMMENTS_PAGE_SIZE = 20;

// The roots of a target, read page by page. Each source of a chapter has its own list, as the server asks per source.
const commentsOptions = (target: CommentTarget) => {
  const params = { page_size: COMMENTS_PAGE_SIZE };
  return target.kind === 'chapter'
    ? getNovelsChapterCommentsRetrieveInfiniteQueryOptions(target.novelSlug, target.sourceSlug, target.chapterNumber, params, {
        query: { initialPageParam: 1, getNextPageParam: (last) => nextPageOf(last.data.next) },
      })
    : getNovelsCommentsRetrieveInfiniteQueryOptions(target.novelSlug, params, {
        query: { initialPageParam: 1, getNextPageParam: (last) => nextPageOf(last.data.next) },
      });
};

// Comments of a chapter or a novel: the query cache holds them, so a target already loaded shows at once
export function useComments(target: CommentTarget): CommentsView {
  const queryClient = useQueryClient();
  const options = commentsOptions(target);
  const key = options.queryKey;
  const query = useInfiniteQuery(options);
  const addChapterComment = useNovelsChapterCommentsAddCreate();
  const addNovelComment = useNovelsCommentsAddCreate();

  const roots = useMemo(
    () => (query.data ? query.data.pages.flatMap((page) => page.data.results) : NO_ROOTS),
    [query.data],
  );

  // Applies a change to the roots of every loaded page; a target not in the cache is left alone
  const changeRoots = (change: (roots: Comment[]) => Comment[]) => {
    queryClient.setQueryData(key, (old) =>
      old && {
        ...old,
        pages: old.pages.map((page) => ({ ...page, data: { ...page.data, results: change(page.data.results) } })),
      },
    );
  };

  // Puts a new root comment first on the first page, unless it is already there
  const addRoot = (comment: Comment) => {
    queryClient.setQueryData(key, (old) => {
      if (!old || old.pages.length === 0) return old;
      const [first, ...rest] = old.pages;
      const results = first.data.results.some((c) => c.id === comment.id)
        ? first.data.results
        : [comment, ...first.data.results];
      return { ...old, pages: [{ ...first, data: { ...first.data, results } }, ...rest] };
    });
  };

  // Posts a root comment or a reply to the target; the created comment goes into the cache without a reload
  const post = async (data: CommentFormData): Promise<Comment> => {
    const created =
      target.kind === 'chapter'
        ? (await addChapterComment.mutateAsync({
            novelSlug: target.novelSlug,
            sourceSlug: target.sourceSlug,
            chapterNumber: target.chapterNumber,
            data,
          })).data
        : (await addNovelComment.mutateAsync({ novelSlug: target.novelSlug, data })).data;
    const comment = toCommentThread(created);
    const parentId = data.parent_id;
    if (parentId) changeRoots((roots) => insertReply(roots, parentId, comment));
    else addRoot(comment);
    return comment;
  };

  return {
    roots,
    loading: query.isPending,
    error: query.isError && !query.data ? query.error : null,
    retry: () => void query.refetch(),
    hasMore: query.hasNextPage,
    loadingMore: query.isFetchingNextPage,
    loadMore: () => {
      if (query.hasNextPage && !query.isFetchingNextPage) void query.fetchNextPage();
    },
    post,
    // Puts an updated comment (vote, edit) in place, keeping the replies shown
    update: (comment: Comment) => changeRoots((roots) => replaceComment(roots, comment)),
  };
}
