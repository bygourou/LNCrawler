import api from './api';
import type { Job, SearchResults, SearchStatus } from '@models/downloader_types';

// Search service functions
export const searchService = {
  startSearch: async (query: string): Promise<Job> => {
    const response = await api.post('/downloader/search/start/', { query });
    return response.data as Job;
  },

  getSearchStatus: async (jobId: string): Promise<SearchStatus> => {
    const response = await api.get(`/downloader/search/status/${jobId}/`);

    // Calculate progress percentage if not already provided
    if (response.data.progress !== undefined && response.data.total_items !== undefined) {
      const total = response.data.total_items || 1;
      response.data.progress_percentage = Math.floor((response.data.progress / total) * 100);
    }

    return response.data as SearchStatus;
  },

  getSearchResults: async (jobId: string): Promise<SearchResults> => {
    const response = await api.get(`/downloader/search/results/${jobId}/`);
    return response.data as SearchResults;
  },
};
