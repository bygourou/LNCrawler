import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNotification } from '@context/NotificationContext';
import { novelService } from '@services/novel.service';
import { usePrepareSourceEpub } from '../generated/api/endpoints/novels/novels';
import { useGetJob } from '../generated/api/endpoints/downloader/downloader';
import { apiErrorMessage } from '@utils/apiError';
import { pollJob, pollRetry } from '@components/downloader/downloadPolling';

const POLL_INTERVAL_MS = 2000;

// Trigger a browser download of a URL without leaving the page.
const triggerDownload = (url: string) => {
  const link = document.createElement('a');
  link.href = url;
  link.download = '';
  document.body.appendChild(link);
  link.click();
  link.remove();
};

// A background build being polled: its download starts once the job completes.
interface PendingBuild {
  key: string;
  url: string;
  jobId: string;
}

// Downloads a source as EPUB. The backend either serves a fresh file right away
// (state "ready") or queues a background job (state "pending") that we poll until it completes.
// preparingKey is 'full' or the volume number of the build in progress, or null.
export function useEpubDownload(novelSlug: string, sourceSlug: string) {
  const { t } = useTranslation();
  const { notify, update, dismiss } = useNotification();
  const { mutateAsync: prepareSourceEpubAsync } = usePrepareSourceEpub();
  const [preparingKey, setPreparingKey] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingBuild | null>(null);

  // Synchronous guard against double clicks, before the state above has rendered.
  const activeKeyRef = useRef<string | null>(null);
  const toastRef = useRef<number | null>(null);
  const mountedRef = useRef(false);

  // Polled every 2 s until the job completes or fails; the effect below reacts to its state.
  const jobQuery = useGetJob(pending?.jobId ?? '', {
    query: {
      enabled: pending !== null,
      refetchInterval: pollJob(POLL_INTERVAL_MS),
      refetchIntervalInBackground: true,
      retry: pollRetry,
    },
  });
  const job = pending ? jobQuery.data?.data : undefined;

  const closeToast = useCallback(() => {
    if (toastRef.current !== null) {
      dismiss(toastRef.current);
      toastRef.current = null;
    }
  }, [dismiss]);

  // Shows the build's state in the toast: opens it on the first call, updates it afterwards.
  const showJob = useCallback(
    (job: { status?: string; progress?: number; total_items?: number; progress_percentage: number }) => {
      const total = job.total_items ?? 0;
      const done = job.progress ?? 0;
      const content =
        job.status === 'created'
          ? { message: t('sourceDetail.epubQueued'), progress: 'indeterminate' as const }
          : total > 0
            ? {
                message: t('sourceDetail.epubProgress', { done, total }),
                progress: job.progress_percentage,
              }
            : { message: t('sourceDetail.epubPreparing'), progress: 'indeterminate' as const };
      if (toastRef.current === null) {
        toastRef.current = notify({ ...content, severity: 'info', duration: null });
      } else {
        update(toastRef.current, content);
      }
    },
    [notify, update, t],
  );

  // Reset the in-progress state once a build has ended (success, failure or error).
  const finish = useCallback(() => {
    setPending(null);
    closeToast();
    activeKeyRef.current = null;
    if (mountedRef.current) setPreparingKey(null);
  }, [closeToast]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      closeToast();
    };
  }, [closeToast]);

  // React to each polled state of the background build.
  useEffect(() => {
    if (!pending) return;
    if (jobQuery.isError) {
      finish();
      notify({
        message: apiErrorMessage(jobQuery.error) ?? t('sourceDetail.epubFailed'),
        severity: 'error',
      });
    } else if (job?.status === 'download_completed') {
      finish();
      triggerDownload(pending.url);
    } else if (job?.status === 'failed') {
      finish();
      notify({
        message: job.error_message || t('sourceDetail.epubFailed'),
        severity: 'error',
      });
    } else if (job) {
      showJob(job);
    }
  }, [pending, job, jobQuery.isError, jobQuery.error, finish, notify, showJob, t]);

  const startDownload = useCallback(
    async (volume?: number) => {
      // Only one build at a time: ignore clicks while one is still being prepared.
      if (activeKeyRef.current !== null) return;

      const key = volume === undefined ? 'full' : String(volume);
      const url = novelService.getSourceEpubUrl(novelSlug, sourceSlug, volume);
      activeKeyRef.current = key;
      setPreparingKey(key);

      try {
        const { data: result } = await prepareSourceEpubAsync({ novelSlug, sourceSlug, params: { volume } });
        if (!mountedRef.current) return;

        if (result.state !== 'pending') {
          finish();
          triggerDownload(url);
          return;
        }

        const preparedJob = result.job;
        if (!preparedJob) {
          finish();
          notify({ message: t('sourceDetail.epubFailed'), severity: 'error' });
          return;
        }
        showJob(preparedJob);
        setPending({ key, url, jobId: String(preparedJob.id) });
      } catch (err) {
        finish();
        notify({
          message: apiErrorMessage(err) ?? t('sourceDetail.epubFailed'),
          severity: 'error',
        });
      }
    },
    [novelSlug, sourceSlug, prepareSourceEpubAsync, notify, showJob, t, finish],
  );

  return { startDownload, preparingKey };
}
