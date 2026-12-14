import { useCallback, useEffect, useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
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
import { downloaderJobsCancelCreate, listJobs } from '../../generated/api/endpoints/downloader/downloader';
import type { Job } from '../../generated/api/model/job';
import { getApiErrorMessage } from '@utils/apiError';
import { formatDateTime } from '@utils/Misc';
import { formatProgress } from '@utils/progressUnit';
import PageNav from '@components/common/PageNav';

const POLLING_INTERVAL = 3000; // 3 seconds

const RunningJobsPage = () => {
  const { t, i18n } = useTranslation();
  const [jobs, setJobs] = useState<Job[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);

  const fetchJobs = useCallback(async () => {
    try {
      const { data } = await listJobs({ active: true, job_type: 'download', page, page_size: 20 });
      setJobs(data.results);
      setTotalPages(data.total_pages);
      setError(null);
    } catch (err) {
      console.error('Error fetching running jobs:', err);
      setError(getApiErrorMessage(err, t, 'downloader.jobsLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t, page]);

  useEffect(() => {
    void fetchJobs();
    const intervalId = setInterval(() => void fetchJobs(), POLLING_INTERVAL);
    return () => clearInterval(intervalId);
  }, [fetchJobs]);

  const handleCancel = async (jobId: string) => {
    try {
      await downloaderJobsCancelCreate(jobId);
      await fetchJobs();
    } catch (err) {
      console.error('Error cancelling job:', err);
      setError(getApiErrorMessage(err, t, 'downloader.jobCancelFailed'));
    }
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
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError(null)}>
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
                <Button size="small" color="error" onClick={() => void handleCancel(job.id)}>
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
