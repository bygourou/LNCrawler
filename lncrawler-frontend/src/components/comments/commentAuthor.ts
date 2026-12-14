import type { UserCompact } from '../../generated/api/model/userCompact';
import type { User } from '@models/user_types';

// The fields read from a comment's author. The API sends `user: null` for a guest comment,
// although the generated `user` is not nullable.
export type CommentAuthor = { author_name: string; user: Pick<UserCompact, 'username'> | null };

// The name shown for a comment: the account's username, or the name a guest wrote
export const commentAuthorName = (comment: CommentAuthor): string =>
  comment.user?.username || comment.author_name;

// True when the comment was written by this account
export const isOwnComment = (comment: Pick<CommentAuthor, 'user'>, user: User | null): boolean =>
  !!user && !!comment.user && user.username === comment.user.username;

// The author name sent with a new comment: the account's username when signed in, else the name typed
export const resolveAuthorName = (isAuthenticated: boolean, user: User | null, guestName: string): string =>
  isAuthenticated && user ? user.username : guestName;
