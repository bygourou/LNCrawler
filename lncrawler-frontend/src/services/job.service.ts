import api from './api';
import type { Job } from '@models/downloader_types';

export const jobService = {
  cancelJob: async (jobId: string): Promise<void> => {
    await api.post(`/downloader/jobs/cancel/${jobId}/`);
  },

  listJobs: async (activeOnly = false, jobType?: string): Promise<Job[]> => {
    const params = {
      ...(activeOnly ? { active: 1 } : {}),
      ...(jobType ? { job_type: jobType } : {}),
    };
    const response = await api.get('/downloader/jobs/', { params });
    return response.data as Job[];
  },

  getJobDetails: async (jobId: string): Promise<Job> => {
    const response = await api.get(`/downloader/jobs/${jobId}/`);
    return response.data as Job;
  },
};
