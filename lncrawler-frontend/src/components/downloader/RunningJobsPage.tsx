import { useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { keepPreviousData, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Container,
  LinearProgress,
  Paper,
  Stack,
  Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import { getListJobsQueryKey, useDownloaderJobsCancelCreate, useListJobs } from '../../generated/api/endpoints/downloader/downloader';
import type { Job } from '../../generated/api/model/job';
import { getApiErrorMessage } from '@utils/apiError';
import { formatDateTime } from '@utils/Misc';
import { formatProgress } from '@utils/progressUnit';
import PageNav from '@components/common/PageNav';

const POLLING_INTERVAL = 3000; // 3 seconds

const RunningJobsPage = () => {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  // Polled every 3 s; the previous page stays on screen while the next one loads.
  const jobsQuery = useListJobs(
    { active: true, job_type: 'download', page, page_size: 20 },
    { query: { refetchInterval: POLLING_INTERVAL, refetchIntervalInBackground: true, placeholderData: keepPreviousData } },
  );
  const jobs = jobsQuery.data?.data.results ?? [];
  const totalPages = jobsQuery.data?.data.total_pages ?? 1;
  const loading = jobsQuery.isPending;

  // The alert can be closed: remember which load error was dismissed.
  const [dismissedError, setDismissedError] = useState<unknown>(null);
  const listFailed = jobsQuery.isError && jobsQuery.error !== dismissedError;

  const cancel = useDownloaderJobsCancelCreate({
    mutation: {
      onSuccess: () => {
        void queryClient.invalidateQueries({ queryKey: getListJobsQueryKey() });
      },
    },
  });

  const error = listFailed
    ? getApiErrorMessage(jobsQuery.error, t, 'downloader.jobsLoadFailed')
    : cancel.isError
      ? getApiErrorMessage(cancel.error, t, 'downloader.jobCancelFailed')
      : null;
  const dismissError = () => {
    if (listFailed) setDismissedError(jobsQuery.error);
    else cancel.reset();
  };

  const jobTitle = (job: Job) =>
    job.selected_novel?.title || job.query || t('downloader.jobUntitled');
  const jobLink = (job: Job) =>
    job.job_type === 'download' ? `/download/status/${job.id}` : `/download/search/${job.id}`;

  return (
    <Container maxWidth="md">
      <Box sx={{ my: 2 }}>
        <Typography variant="h5" component="h1" gutterBottom>
          {t('downloader.jobsHeading')}
        </Typography>
        <Typography variant="body2" color="text.secondary" gutterBottom>
          {t('downloader.jobsSubtitle')}
        </Typography>
      </Box>

      {error && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={dismissError}>
          {error}
        </Alert>
      )}

      {loading && jobs.length === 0 ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : jobs.length === 0 ? (
        <Paper sx={{ p: 3, textAlign: 'center' }}>
          <Typography sx={{ mb: 2 }}>{t('downloader.jobsEmpty')}</Typography>
          <Button variant="contained" component={RouterLink} to="/download">
            {t('downloader.jobsBackToAdd')}
          </Button>
        </Paper>
      ) : (
        <>
        <Stack spacing={2}>
          {jobs.map((job) => (
            <Paper key={job.id} sx={{ p: 2 }}>
              <Stack
                direction="row"
                sx={{ alignItems: 'center', flexWrap: 'wrap', gap: 1, mb: 1 }}
              >
                <Typography variant="subtitle1" sx={{ fontWeight: 'bold', flexGrow: 1 }}>
                  {jobTitle(job)}
                </Typography>
                <Chip
                  size="small"
                  label={
                    job.job_type === 'download'
                      ? t('downloader.jobDownload')
                      : t('downloader.jobSearch')
                  }
                  variant="outlined"
                />
                <Chip size="small" label={job.status_display} color="primary" />
              </Stack>

              {job.total_items > 0 && (
                <Box sx={{ mb: 1 }}>
                  <LinearProgress
                    variant="determinate"
                    value={job.progress_percentage}
                    sx={{ height: 8, borderRadius: 1 }}
                  />
                  <Typography variant="body2" color="text.secondary" sx={{ textAlign: 'right', mt: 0.5 }}>
                    {formatProgress(t, job.progress, job.total_items, job.progress_unit)}
                  </Typography>
                </Box>
              )}

              <Stack
                direction="row"
                sx={{ alignItems: 'center', flexWrap: 'wrap', gap: 1 }}
              >
                <Typography variant="caption" color="text.secondary" sx={{ flexGrow: 1 }}>
                  {t('downloader.jobCreated')}: {formatDateTime(job.created_at, i18n.language)}
                </Typography>
                <Button size="small" component={RouterLink} to={jobLink(job)}>
                  {t('downloader.jobView')}
                </Button>
                <Button size="small" color="error" onClick={() => cancel.mutate({ jobId: job.id })}>
                  {t('downloader.jobCancel')}
                </Button>
              </Stack>
            </Paper>
          ))}
        </Stack>
        <PageNav page={page} totalPages={totalPages} onChange={setPage} sx={{ mt: 3 }} />
        </>
      )}
    </Container>
  );
};

export default RunningJobsPage;
