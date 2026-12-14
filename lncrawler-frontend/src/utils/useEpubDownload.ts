import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNotification } from '@context/NotificationContext';
import { novelService } from '@services/novel.service';
import { prepareSourceEpub } from '../generated/api/endpoints/novels/novels';
import { getJob } from '../generated/api/endpoints/downloader/downloader';
import { apiErrorMessage, isClientError } from '@utils/apiError';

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

// Downloads a source as EPUB. The backend either serves a fresh file right away
// (state "ready") or queues a background job (state "pending") that we poll until it completes.
// preparingKey is 'full' or the volume number of the build in progress, or null.
export function useEpubDownload(novelSlug: string, sourceSlug: string) {
  const { t } = useTranslation();
  const { notify, update, dismiss } = useNotification();
  const [preparingKey, setPreparingKey] = useState<string | null>(null);

  const activeKeyRef = useRef<string | null>(null);
  // Identifies the build currently being polled, so a late response from an
  // ended build is ignored.
  const runRef = useRef<object | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const toastRef = useRef<number | null>(null);
  const mountedRef = useRef(false);

  const stopPolling = useCallback(() => {
    runRef.current = null;
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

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
    stopPolling();
    closeToast();
    activeKeyRef.current = null;
    if (mountedRef.current) setPreparingKey(null);
  }, [stopPolling, closeToast]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopPolling();
      closeToast();
    };
  }, [stopPolling, closeToast]);

  const startDownload = useCallback(
    async (volume?: number) => {
      // Only one build at a time: ignore clicks while one is still being prepared.
      if (activeKeyRef.current !== null) return;

      const key = volume === undefined ? 'full' : String(volume);
      const url = novelService.getSourceEpubUrl(novelSlug, sourceSlug, volume);
      activeKeyRef.current = key;
      setPreparingKey(key);

      try {
        const { data: result } = await prepareSourceEpub(novelSlug, sourceSlug, { volume });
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
        const jobId = String(preparedJob.id);
        showJob(preparedJob);

        // Poll with chained timeouts so requests never overlap.
        const run = {};
        runRef.current = run;
        const poll = async () => {
          let job;
          try {
            job = (await getJob(jobId)).data;
          } catch (err) {
            if (runRef.current !== run) return;
            if (isClientError(err)) {
              // A 4xx is definitive (e.g. the job is gone): it will never report a final state.
              finish();
              notify({ message: apiErrorMessage(err) ?? t('sourceDetail.epubFailed'), severity: 'error' });
              return;
            }
            // Transient network error: keep polling until the job reports a final state.
          }
          if (runRef.current !== run) return;

          if (job?.status === 'download_completed') {
            finish();
            triggerDownload(url);
          } else if (job?.status === 'failed') {
            finish();
            notify({
              message: job.error_message || t('sourceDetail.epubFailed'),
              severity: 'error',
            });
          } else {
            if (job) showJob(job);
            timerRef.current = setTimeout(() => void poll(), POLL_INTERVAL_MS);
          }
        };
        timerRef.current = setTimeout(() => void poll(), POLL_INTERVAL_MS);
      } catch (err) {
        finish();
        notify({
          message: apiErrorMessage(err) ?? t('sourceDetail.epubFailed'),
          severity: 'error',
        });
      }
    },
    [novelSlug, sourceSlug, notify, showJob, t, finish],
  );

  return { startDownload, preparingKey };
}
