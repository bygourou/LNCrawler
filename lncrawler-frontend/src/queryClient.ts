import { QueryClient } from '@tanstack/react-query';

// A 4xx is the server answering on purpose (not found, forbidden, bad input): repeating it changes nothing.
// Anything else (5xx, a network failure with no response) gets one more try.
export const shouldRetry = (failureCount: number, error: unknown): boolean => {
  const status = (error as { response?: { status?: number } } | undefined)?.response?.status;
  if (status !== undefined && status >= 400 && status < 500) return false;
  return failureCount < 1;
};

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: shouldRetry,
      // Within this window a remount (back/forward, returning to a page) reuses the cache without a request.
      staleTime: 30_000,
      // Reader and novel pages carry large payloads and per-account state: a tab switch should not refetch them all.
      refetchOnWindowFocus: false,
    },
  },
});

// Called when the account changes. Inactive queries (nothing on screen) are dropped. Active ones
// (mounted views) go back to their initial state and refetch under the new session, so those views
// keep updating. Plain clear() would detach them from the cache until they remount.
// Call it once the new token is stored (or removed), so the refetch uses the new session.
export const resetServerState = () => {
  queryClient.removeQueries({ type: 'inactive' });
  return queryClient.resetQueries({ type: 'active' });
};

// Every cached source page or novel detail of one novel: their keys start with `/novels/<slug>/`.
// A rating, a vote or a bookmark changes the counts shown on all of them.
export const invalidateNovelQueries = (novelSlug: string) =>
  queryClient.invalidateQueries({
    predicate: (query) => {
      const head = query.queryKey[0];
      return typeof head === 'string' && head.startsWith(`/novels/${novelSlug}/`);
    },
  });
