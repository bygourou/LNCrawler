import { useQuery } from '@tanstack/react-query';
import { getSearchStatus } from '@services/search.service';
import { isClientError } from '@utils/apiError';
import type { DownloadStatus } from '../../generated/api/model/downloadStatus';
import type { Job } from '../../generated/api/model/job';
import type { SearchStatus } from '../../generated/api/model/searchStatus';

// Attempts per poll before the query gives up and shows its error (a 4xx is final at once).
const POLL_ATTEMPTS = 3;

// Retry policy for a polled query. TanStack passes the failures before this one (0 on the first):
// retry while attempts remain, never on a definitive 4xx.
export const pollRetry = (failureCount: number, error: unknown): boolean =>
  !isClientError(error) && failureCount < POLL_ATTEMPTS - 1;

type PollState<TData> = { state: { status: string; data: TData | undefined } };

// refetchInterval: poll every `intervalMs` until `isFinished` holds or the query has given up
// (status 'error'). Pair it with refetchIntervalInBackground so a background tab keeps polling.
export const pollUntil =
  <TData>(intervalMs: number, isFinished: (data: TData) => boolean) =>
  (query: PollState<TData>): number | false => {
    if (query.state.status === 'error') return false;
    const { data } = query.state;
    return data !== undefined && isFinished(data) ? false : intervalMs;
  };

export const isDownloadFinished = (
  status: Pick<DownloadStatus, 'download_completed' | 'job_status'>,
): boolean => status.download_completed || status.job_status === 'failed';

export const isSearchFinished = (
  status: Pick<SearchStatus, 'search_completed' | 'status' | 'error'>,
): boolean => status.search_completed || status.status === 'failed' || Boolean(status.error);

export const isJobFinished = (job: Pick<Job, 'status'>): boolean =>
  job.status === 'download_completed' || job.status === 'failed';

// The envelope shapes are structural: generated responses carry { data, status, headers }.
export const pollDownloadStatus = (intervalMs: number) =>
  pollUntil(intervalMs, (res: { data: DownloadStatus }) => isDownloadFinished(res.data));

export const pollJob = (intervalMs: number) =>
  pollUntil(intervalMs, (res: { data: Job }) => isJobFinished(res.data));

// Search status is read by a service with real logic (progress percentage), so it is a plain queryFn.
export const useSearchStatus = (jobId: string | undefined, intervalMs: number) =>
  useQuery({
    queryKey: ['getSearchStatus', jobId],
    queryFn: () => getSearchStatus(jobId ?? ''),
    enabled: Boolean(jobId),
    refetchInterval: pollUntil(intervalMs, isSearchFinished),
    refetchIntervalInBackground: true,
    retry: pollRetry,
  });
