import api from './api';
import { DownloadParams, DownloadResults, DownloadStatus, Job } from '@models/downloader_types';

export const downloadService = {
  startDownload: async (
    jobId: string,
    params: DownloadParams
  ): Promise<Job> => {
    const response = await api.post(`/downloader/download/start/${jobId}/`, params);
    return response.data as Job;
  },

  // New method for direct URL downloads
  startDirectDownload: async (novelUrl: string): Promise<Job> => {
    const response = await api.post('/downloader/download/start-direct/', { novel_url: novelUrl });
    return response.data as Job;
  },

  getDownloadStatus: async (jobId: string) => {
    const response = await api.get(`/downloader/download/status/${jobId}/`);
    return response.data as DownloadStatus;
  },

  getDownloadResults: async (jobId: string): Promise<DownloadResults> => {
    const response = await api.get(`/downloader/download/results/${jobId}/`);
    return response.data as DownloadResults;
  },
};
