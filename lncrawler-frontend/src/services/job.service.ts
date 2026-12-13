import api from './api';
import type { Job } from '@models/downloader_types';
import type { Paginated } from '@models/pagination';

export const jobService = {
  cancelJob: async (jobId: string): Promise<void> => {
    await api.post(`/downloader/jobs/cancel/${jobId}/`);
  },

  listJobs: async (activeOnly = false, jobType?: string, page = 1, pageSize = 20): Promise<Paginated<Job>> => {
    const params = {
      page,
      page_size: pageSize,
      ...(activeOnly ? { active: 1 } : {}),
      ...(jobType ? { job_type: jobType } : {}),
    };
    const response = await api.get('/downloader/jobs/', { params });
    return response.data as Paginated<Job>;
  },

  getJobDetails: async (jobId: string): Promise<Job> => {
    const response = await api.get(`/downloader/jobs/${jobId}/`);
    return response.data as Job;
  },
};
