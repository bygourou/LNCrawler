import { downloaderSearchStatusRetrieve } from '../generated/api/endpoints/downloader/downloader';
import type { SearchStatus } from '../generated/api/model/searchStatus';

// Status of a search job. The progress percentage is computed here when the API
// sends the raw counts (the progress_percentage it sends is then replaced).
export const getSearchStatus = async (jobId: string): Promise<SearchStatus> => {
  const response = await downloaderSearchStatusRetrieve(jobId);
  const status = response.data;
  if (status.progress === undefined || status.total_items === undefined) return status;
  const total = status.total_items || 1;
  return { ...status, progress_percentage: Math.floor((status.progress / total) * 100) };
};
