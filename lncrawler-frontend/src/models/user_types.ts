import type { UserCompact } from '../generated/api/model';

// A user as the lists show them (friends, search results, collaborators). Also used by other domains' imports.
export type User = UserCompact;

// The viewer's friendship with a profile. The API sends it as a plain string; the viewer-side values are these.
export type FriendshipStatus = 'self' | 'friends' | 'request_sent' | 'request_received' | 'none';

const FRIENDSHIP_STATUSES: readonly FriendshipStatus[] = ['self', 'friends', 'request_sent', 'request_received', 'none'];

export const isFriendshipStatus = (value: string): value is FriendshipStatus =>
  FRIENDSHIP_STATUSES.some((status) => status === value);
