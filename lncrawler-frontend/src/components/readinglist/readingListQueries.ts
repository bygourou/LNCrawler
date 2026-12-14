import { queryClient } from '../../queryClient';

// The collections of reading lists: the lists page, the lists a user owns (add-to-list dialog)
// and the reading lists on a profile.
const isListCollection = (key: string): boolean =>
  key === '/reading-lists/' ||
  key.startsWith('/users/reading-lists/') ||
  (key.startsWith('/users/profile/') && key.endsWith('/reading-lists/'));

// After a change inside a list (its items, collaborators, details) or a novel added to one.
export const invalidateReadingListQueries = (): Promise<void> =>
  queryClient.invalidateQueries({
    predicate: ({ queryKey }) => typeof queryKey[0] === 'string' && (isListCollection(queryKey[0]) || queryKey[0].startsWith('/reading-lists/')),
  });

// After a list is created or deleted. An open detail is left alone: refetching a deleted list would 404.
export const invalidateReadingListCollections = (): Promise<void> =>
  queryClient.invalidateQueries({
    predicate: ({ queryKey }) => typeof queryKey[0] === 'string' && isListCollection(queryKey[0]),
  });
