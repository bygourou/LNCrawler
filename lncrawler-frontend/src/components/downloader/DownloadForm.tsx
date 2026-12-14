import { useParams, useNavigate, useLocation } from 'react-router-dom';
import {
  Box,
  Typography,
  Button,
  Paper,
  CircularProgress,
  Alert,
  Container
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import { useDownloaderDownloadStartCreate } from '../../generated/api/endpoints/downloader/downloader';
import { getApiErrorMessage } from '@utils/apiError';
import type { StartDownloadInputRequest } from '../../generated/api/model/startDownloadInputRequest';
import DownloadStepper from './DownloadStepper';

interface DownloadFormLocationState {
  novelUrl?: string;
  title?: string;
  added?: boolean;
}

const DownloadForm = () => {
  const { t } = useTranslation();
  const { jobId, novelIndex = '0', sourceIndex = '0' } = useParams<{
    jobId: string;
    novelIndex: string;
    sourceIndex: string;
  }>();
  const navigate = useNavigate();
  const location = useLocation();
  const selected = (location.state ?? {}) as DownloadFormLocationState;

  const startDownload = useDownloaderDownloadStartCreate();
  const loading = startDownload.isPending;
  const error = startDownload.isError ? getApiErrorMessage(startDownload.error, t, 'downloader.downloadError') : null;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();

    if (!jobId) return;

    const downloadParams: StartDownloadInputRequest = {
      novel_index: parseInt(novelIndex, 10),
      source_index: parseInt(sourceIndex, 10),
      ...(selected.novelUrl && { novel_url: selected.novelUrl })
    };

    startDownload.mutate(
      { jobId, data: downloadParams },
      { onSuccess: ({ data: response }) => void navigate(`/download/status/${response.id ?? jobId}`) },
    );
  };

  return (
    <Container maxWidth="md">
      <DownloadStepper activeStep="download" />
      <Paper sx={{ p: 3, maxWidth: 'md', mx: 'auto', mt: 2 }}>
        <Typography variant="h5" gutterBottom>
          {t('downloader.downloadOptions')}
        </Typography>

        {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}

        <Box component="form" onSubmit={(e) => void handleSubmit(e)}>
          {selected.novelUrl && (
            <Box sx={{ mb: 2 }}>
              <Typography variant="subtitle1" sx={{ fontWeight: 'bold' }}>
                {selected.title || selected.novelUrl}
              </Typography>
              {selected.title && (
                <Typography variant="body2" sx={{ color: 'text.secondary', wordBreak: 'break-all' }}>
                  {selected.novelUrl}
                </Typography>
              )}
            </Box>
          )}
          <Typography variant="body1" sx={{ mb: 3 }}>
            {t(selected.added ? 'downloader.downloadBodyUpdate' : 'downloader.downloadBody')}
          </Typography>

          <Box sx={{ display: 'flex', gap: 2 }}>
            <Button
              variant="outlined"
              onClick={() => void navigate(-1)}
              disabled={loading}
            >
              {t('downloader.back')}
            </Button>

            <Button
              type="submit"
              variant="contained"
              disabled={loading}
            >
              {loading ? (
                <>
                  <CircularProgress size={24} sx={{ mr: 1 }} />
                  {t(selected.added ? 'downloader.startingUpdate' : 'downloader.startingDownload')}
                </>
              ) : (
                t(selected.added ? 'downloader.startUpdate' : 'downloader.startDownload')
              )}
            </Button>
          </Box>
        </Box>
      </Paper>
    </Container>
  );
};

export default DownloadForm;
