import api, { getCsrfToken } from './api';
import { API_BASE_URL } from './config';
import {
  getUsersReadingHistoryPositionChapterCreateUrl,
  usersReadingHistoryPositionChapterCreate,
} from '../generated/api/endpoints/users/users';
import type { UsersBookmarksNovelsRetrieveParams, UsersBookmarksNovelsRetrieveSort } from '../generated/api/model';

export type LibrarySort = UsersBookmarksNovelsRetrieveSort;

export const LIBRARY_SORTS: LibrarySort[] = ['custom', 'title', 'date_added', 'rating'];

interface LibraryQuery {
  page?: number;
  pageSize?: number;
  search?: string;
  folder?: string;
  sort?: LibrarySort;
  languages?: string[];
}

// Shared by the own and the public library lists: the defaults and the empty filters left out
export const buildLibraryParams = (query: LibraryQuery = {}): UsersBookmarksNovelsRetrieveParams => ({
  page: query.page ?? 1,
  page_size: query.pageSize ?? 24,
  search: query.search || undefined,
  folder: query.folder || undefined,
  sort: query.sort || undefined,
  languages: query.languages,
});

const userService = {
  // Save the reading position: the chapter being read, and the progress through it (0..1).
  // keepalive lets the request outlive the page, for saves sent as it is left.
  saveReadingPosition: async (
    novelSlug: string,
    sourceSlug: string,
    chapterNumber: number,
    progress: number,
    options?: { keepalive?: boolean }
  ): Promise<void> => {
    if (!options?.keepalive) {
      await usersReadingHistoryPositionChapterCreate(novelSlug, sourceSlug, chapterNumber, { progress });
      return;
    }
    // The http client does not pass keepalive on, so this is a plain fetch with the same headers
    const path = getUsersReadingHistoryPositionChapterCreateUrl(novelSlug, sourceSlug, chapterNumber);
    const csrfToken = getCsrfToken();
    const response = await fetch(`${API_BASE_URL}${path}`, {
      method: 'POST',
      keepalive: true,
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        ...api.defaults.headers.common,
        ...(csrfToken ? { 'X-CSRFToken': csrfToken } : {}),
      },
      body: JSON.stringify({ progress }),
    });
    if (!response.ok) {
      // Shaped like the http client's error, so the status can be read the same way
      throw Object.assign(new Error(`Request failed with status code ${response.status}`), {
        response: { status: response.status },
      });
    }
  },
};

export { userService };
