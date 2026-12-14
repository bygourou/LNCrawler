import { queryClient } from '../../queryClient';

// Every cached profile of one user (or of every user when no name is given): their keys start with `/users/profile/<username>/`.
export const invalidateProfileQueries = (username?: string) =>
  queryClient.invalidateQueries({
    predicate: (query) => {
      const head = query.queryKey[0];
      const prefix = username ? `/users/profile/${username}/` : '/users/profile/';
      return typeof head === 'string' && head.startsWith(prefix);
    },
  });

// A friendship change alters the friends lists and requests (`/friends/...`) and the friendship status
// shown on the profiles of the people involved (`/users/profile/...`).
export const invalidateFriendshipQueries = () =>
  queryClient.invalidateQueries({
    predicate: (query) => {
      const head = query.queryKey[0];
      return typeof head === 'string' && (head.startsWith('/friends/') || head.startsWith('/users/profile/'));
    },
  });
