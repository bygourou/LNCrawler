import { queryClient } from '../../queryClient';
import type { usersBookmarksNovelsRetrieve } from '../../generated/api/endpoints/users/users';
import type { NovelLibrary as LibraryNovel } from '../../generated/api/model';

// The owner's library list: one cached envelope per (folder, search, sort, page). Each carries the
// folders and the recommendations too, so the folder bar, the grid and the counts move together.
export type LibraryResponse = Awaited<ReturnType<typeof usersBookmarksNovelsRetrieve>>;
export type LibraryPageData = LibraryResponse['data'];
export interface LibraryListParams {
  folder?: string;
  search?: string;
}

const LIBRARY_LIST_KEY = ['/users/bookmarks/novels/'] as const;

export const selectLibraryPage = (response: LibraryResponse): LibraryPageData => response.data;

// Whether a novel sits in the folder view given by the list's `folder` param.
export const inView = (view: string | undefined, folderId: string | null | undefined): boolean => {
  if (!view || view === 'all') return true;
  if (view === 'unfiled') return !folderId;
  return view === folderId;
};

export const snapshotLibraryLists = () =>
  queryClient.getQueriesData<LibraryResponse>({ queryKey: LIBRARY_LIST_KEY });

export const restoreLibraryLists = (snapshot: ReturnType<typeof snapshotLibraryLists>) => {
  for (const [key, cached] of snapshot) queryClient.setQueryData(key, cached);
};

// Applies `update` to every cached list page, given the page's own folder and search params.
export const patchLibraryLists = (
  update: (page: LibraryPageData, params: LibraryListParams) => LibraryPageData,
) => {
  for (const [key, cached] of snapshotLibraryLists()) {
    if (!cached) continue;
    const params = (key[1] ?? {}) as LibraryListParams;
    queryClient.setQueryData<LibraryResponse>(key, { ...cached, data: update(cached.data, params) });
  }
};

// Reorders the one list the user drags in (the custom-order, unfiltered view).
export const setLibraryOrder = (key: readonly unknown[], results: LibraryNovel[]) =>
  queryClient.setQueryData<LibraryResponse>(key, (old) =>
    old ? { ...old, data: { ...old.data, results } } : old,
  );

// Folder, note, move and reorder changes: refetch the lists (and so the folder counts) from the server.
export const invalidateLibraryLists = () =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: LIBRARY_LIST_KEY }),
    queryClient.invalidateQueries({
      predicate: (query) => {
        const head = query.queryKey[0];
        return typeof head === 'string' && head.startsWith('/users/library/');
      },
    }),
  ]);
