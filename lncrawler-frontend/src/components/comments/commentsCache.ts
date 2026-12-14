import type { Comment } from '@models/comments_types';
import type { CommentThreadPage } from '../../generated/api/model/commentThreadPage';
import { insertReply, replaceComment } from './commentTree';
import { createSharedRequests, type SharedRequests } from '@utils/sharedRequest';

// Where comments are posted: a chapter (every source with this chapter number shares them) or a novel
export type CommentTarget =
  | { kind: 'chapter'; novelSlug: string; sourceSlug: string; chapterNumber: number }
  | { kind: 'novel'; novelSlug: string };

// What is known about one target: the root comments loaded so far, with their
// replies, the last page fetched, and whether a further page exists
export interface CommentsState {
  roots: Comment[];
  page: number;
  hasMore: boolean;
}

// One page of the root comments of a target, with their replies
type CommentsFetcher = (target: CommentTarget, page: number) => Promise<CommentThreadPage>;

export interface CommentsCache {
  // The stored state for a target, if it is loaded already; never sends a request
  peek: (target: CommentTarget) => CommentsState | undefined;
  // The comments once; concurrent callers share the request
  load: (target: CommentTarget) => Promise<CommentsState>;
  // Appends the next page of roots; a no-op once every page is loaded
  loadMore: (target: CommentTarget) => Promise<CommentsState | undefined>;
  // A new root comment, shown first
  addRoot: (target: CommentTarget, comment: Comment) => void;
  // A new reply under `parentId`
  addReply: (target: CommentTarget, parentId: string, reply: Comment) => void;
  // An updated comment
  replace: (target: CommentTarget, comment: Comment) => void;
}

// Entries are kept per target: the source of a chapter is not part of the key
const entryKey = (target: CommentTarget) =>
  JSON.stringify(
    target.kind === 'chapter'
      ? [target.novelSlug, 'chapter', target.chapterNumber]
      : [target.novelSlug, 'novel'],
  );

// Creates a cache around `fetchComments`. Only successful responses are kept: a failed request is simply sent again.
export function createCommentsCache(fetchComments: CommentsFetcher): CommentsCache {
  const entries = new Map<string, CommentsState>();
  // The requests on their way, shared by every caller that asks for the same entry
  const inflight: SharedRequests<CommentsState> = createSharedRequests();

  // Applies a change to the loaded state of the target; a state the change leaves as it was is kept
  const update = (target: CommentTarget, change: (state: CommentsState) => CommentsState) => {
    const id = entryKey(target);
    const state = entries.get(id);
    if (state) entries.set(id, change(state));
  };

  // The state with new roots, or the same state when the change did not alter them
  const withRoots = (state: CommentsState, roots: Comment[]): CommentsState =>
    roots === state.roots ? state : { ...state, roots };

  // The state a fetched page extends: its roots appended (a root posted since
  // may have shifted onto this page, so ids already shown are skipped)
  const withPage = (state: CommentsState, page: CommentThreadPage): CommentsState => {
    const shown = new Set(state.roots.map((root) => root.id));
    const fresh = page.results.filter((root) => !shown.has(root.id));
    return {
      roots: fresh.length ? [...state.roots, ...fresh] : state.roots,
      page: state.page + 1,
      hasMore: Boolean(page.next),
    };
  };

  return {
    peek: (target) => entries.get(entryKey(target)),

    load: (target) => {
      const id = entryKey(target);
      const existing = entries.get(id);
      if (existing) return Promise.resolve(existing);
      return inflight.run(
        id,
        () => fetchComments(target, 1),
        (page) => {
          const state: CommentsState = { roots: page.results, page: 1, hasMore: Boolean(page.next) };
          entries.set(id, state);
          return state;
        },
      );
    },

    loadMore: (target) => {
      const id = entryKey(target);
      const existing = entries.get(id);
      if (!existing) return Promise.resolve(undefined);
      if (!existing.hasMore) return Promise.resolve(existing);
      const nextPage = existing.page + 1;
      return inflight.run(
        `${id}#${nextPage}`,
        () => fetchComments(target, nextPage),
        (page) => {
          const current = entries.get(id) ?? existing;
          const state = withPage(current, page);
          entries.set(id, state);
          return state;
        },
      );
    },

    addRoot: (target, comment) =>
      update(target, (state) =>
        state.roots.some((root) => root.id === comment.id)
          ? state
          : { ...state, roots: [comment, ...state.roots] },
      ),

    addReply: (target, parentId, reply) =>
      update(target, (state) => withRoots(state, insertReply(state.roots, parentId, reply))),

    replace: (target, comment) =>
      update(target, (state) => withRoots(state, replaceComment(state.roots, comment))),
  };
}
