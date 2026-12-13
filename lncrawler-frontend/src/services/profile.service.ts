import api from './api';
import { LibraryFolder, LibraryNovel } from '@models/novels_types';
import { User, PublicProfile } from '@models/user_types';
import { ReadingList } from '@models/readinglist_types';
import { Review } from './review.service';
import { buildLibraryParams } from './user.service';
import type { Comment } from '@models/comments_types';
import type { Paginated } from '@models/pagination';

// One novel pinned on the current user's profile, as the pin endpoint returns it.
export interface PinnedNovel {
  id: string;
  novel: string;
  position: number;
  created_at: string;
}

interface PublicLibraryQuery {
  page?: number;
  pageSize?: number;
  search?: string;
  folder?: string;
  sort?: string;
}

const profileService = {
  // Public profile header (bio, banner, socials, gated stats/genres/reads)
  getPublicProfile: async (username: string): Promise<PublicProfile> => {
    const response = await api.get(`/users/profile/${encodeURIComponent(username)}/`);
    return response.data;
  },

  // A user's public library (bookmarks), read-only mirror
  getUserLibrary: async (
    username: string,
    query: PublicLibraryQuery = {}
  ): Promise<Paginated<LibraryNovel> & { folders?: LibraryFolder[]; sort?: string }> => {
    const response = await api.get(`/users/profile/${encodeURIComponent(username)}/library/`, {
      params: buildLibraryParams(query),
    });
    return response.data;
  },

  // A user's reviews
  getUserReviews: async (
    username: string,
    page = 1,
    pageSize = 20
  ): Promise<Paginated<Review>> => {
    const response = await api.get(`/users/profile/${encodeURIComponent(username)}/reviews/`, {
      params: { page, page_size: pageSize },
    });
    return response.data;
  },

  // A user's comments
  getUserComments: async (
    username: string,
    page = 1,
    pageSize = 20
  ): Promise<Paginated<Comment>> => {
    const response = await api.get(`/users/profile/${encodeURIComponent(username)}/comments/`, {
      params: { page, page_size: pageSize },
    });
    return response.data;
  },

  // A user's public reading lists
  getUserReadingLists: async (username: string, page = 1, pageSize = 20): Promise<Paginated<ReadingList>> => {
    const response = await api.get(`/users/profile/${encodeURIComponent(username)}/reading-lists/`, {
      params: { page, page_size: pageSize },
    });
    return response.data;
  },

  // A user's friends
  getUserFriends: async (username: string): Promise<Paginated<User>> => {
    const response = await api.get(`/users/profile/${encodeURIComponent(username)}/friends/`, {
      params: { page_size: 100 },
    });
    return response.data;
  },

  // Pin / unpin a novel on the current user's own profile
  pinNovel: async (novelId: string): Promise<PinnedNovel> => {
    const response = await api.post(`/users/profile/pinned/${novelId}/`);
    return response.data;
  },

  unpinNovel: async (novelId: string): Promise<void> => {
    await api.delete(`/users/profile/pinned/${novelId}/`);
  },
};

export { profileService };
