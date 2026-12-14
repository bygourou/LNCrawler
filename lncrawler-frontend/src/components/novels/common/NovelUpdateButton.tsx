import { Button, Box, LinearProgress, Typography, Alert, Tooltip } from '@mui/material';
import { useTranslation } from 'react-i18next';
import { useDownloaderDownloadStartDirectCreate, useDownloaderDownloadStatusRetrieve } from '../../../generated/api/endpoints/downloader/downloader';
import { getApiErrorMessage } from '@utils/apiError';
import { pollDownloadStatus, pollRetry } from '@components/downloader/downloadPolling';
import UpdateIcon from '@mui/icons-material/Update';
import CheckCircleOutlineIcon from '@mui/icons-material/CheckCircleOutlined';
import ErrorOutlineIcon from '@mui/icons-material/ErrorOutlined';

interface NovelUpdateButtonProps {
  sourceUrl: string;
  novelTitle: string; // For context, potentially in messages
  sourceName?: string; // Shown in place of the generic "Source" label
  disabled?: boolean; // No crawler for this source
}

const POLLING_INTERVAL = 3000; // 3 seconds

const NovelUpdateButton: React.FC<NovelUpdateButtonProps> = ({ sourceUrl, novelTitle, sourceName, disabled = false }) => {
  const { t } = useTranslation();
  // Starting the update returns its job; the job's status is then polled every 3 s until it finishes.
  const startUpdate = useDownloaderDownloadStartDirectCreate();
  const updateJobId = startUpdate.data?.data.id ?? null;
  const statusQuery = useDownloaderDownloadStatusRetrieve(updateJobId ?? '', {
    query: {
      enabled: Boolean(updateJobId),
      refetchInterval: pollDownloadStatus(POLLING_INTERVAL),
      refetchIntervalInBackground: true,
      retry: pollRetry,
    },
  });
  const downloadStatus = statusQuery.data?.data ?? null;
  const updateComplete = downloadStatus?.download_completed === true;
  const updateFailed = !updateComplete && downloadStatus?.job_status === 'failed';

  const isLoading = startUpdate.isPending;
  const isPolling = Boolean(updateJobId) && !updateComplete && !updateFailed && !statusQuery.isError;

  const startFailed = startUpdate.isSuccess && !updateJobId;
  const error = startUpdate.isError
    ? getApiErrorMessage(startUpdate.error, t, 'updateButton.unknownError')
    : startFailed
      ? t('updateButton.startFailed')
      : statusQuery.isError
        ? getApiErrorMessage(statusQuery.error, t, 'updateButton.fetchFailed')
        : updateFailed
          ? t('updateButton.updateFailed')
          : null;

  const handleUpdateClick = () => startUpdate.mutate({ data: { novel_url: sourceUrl } });

  const isUpdating = isLoading || isPolling;

  if (disabled) {
    return (
      <Box sx={{ width: '100%', mt: 2 }}>
        <Tooltip title={t('updateButton.disabledNoCrawler')}>
          <span style={{ display: 'inline-block', width: '100%' }}>
            <Button
              variant="contained"
              color="info"
              startIcon={<UpdateIcon />}
              disabled
              fullWidth
            >
              {sourceName ? t('updateButton.updateFromSource', { title: novelTitle, source: sourceName }) : t('updateButton.updateFrom', { title: novelTitle })}
            </Button>
          </span>
        </Tooltip>
      </Box>
    );
  }

  return (
    <Box sx={{ width: '100%', mt: 2 }}>
      {!isUpdating && !updateComplete && !error && (
        <Button
          variant="contained"
          color="info"
          startIcon={<UpdateIcon />}
          onClick={() => void handleUpdateClick()}
          disabled={isLoading}
          fullWidth
        >
          {isLoading ? t('updateButton.starting') : sourceName ? t('updateButton.updateFromSource', { title: novelTitle, source: sourceName }) : t('updateButton.updateFrom', { title: novelTitle })}
        </Button>
      )}

      {isLoading && !updateJobId && (
        <Box sx={{ display: 'flex', alignItems: 'center', flexDirection: 'column' }}>
          <LinearProgress sx={{ width: '100%', mb: 1 }} />
          <Typography variant="caption">{t('updateButton.initiating')}</Typography>
        </Box>
      )}

      {isPolling && downloadStatus && (
        <Box sx={{ width: '100%' }}>
          <Typography variant="subtitle2" gutterBottom>
            {t('updateButton.updatingStatus', { status: downloadStatus.status_display })}
          </Typography>
          <LinearProgress
            variant="determinate"
            value={downloadStatus.progress_percentage || 0}
            sx={{ height: 10, borderRadius: 5, mb: 1 }}
          />
          <Typography variant="caption">
            {downloadStatus.progress_percentage !== undefined ? `${downloadStatus.progress_percentage}%` : t('updateButton.processing')}
            {downloadStatus.total_chapters > 0 && ` ${t('updateButton.progressOf', { progress: downloadStatus.progress, total: downloadStatus.total_chapters, unit: downloadStatus.progress_unit || 'chapters' })}`}
          </Typography>
        </Box>
      )}

      {updateComplete && downloadStatus && (
        <Alert severity="success" icon={<CheckCircleOutlineIcon fontSize="inherit" />}>
          {t('updateButton.complete', { title: novelTitle })}
        </Alert>
      )}

      {error && (
         <Alert severity="error" icon={<ErrorOutlineIcon fontSize="inherit" />}>
          {error}
        </Alert>
      )}

      {(updateComplete || error) && !isUpdating && (
         <Button
          variant="outlined"
          color="primary"
          startIcon={<UpdateIcon />}
          onClick={() => void handleUpdateClick()}
          sx={{ mt: 1 }}
          fullWidth
        >
          {t('updateButton.tryAgain')}
        </Button>
      )}
    </Box>
  );
};

export default NovelUpdateButton;
