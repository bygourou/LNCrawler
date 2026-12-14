import React, { useState } from 'react';
import {
  Box,
  Typography,
  Grid as Grid,
  Alert,
  CircularProgress,
  useMediaQuery,
  Paper,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import { useUsersReadingHistoryDeleteDestroy, useUsersReadingHistoryRetrieve } from '../../generated/api/endpoints/users/users';
import type { ReadingHistoryListItemCard as ReadingHistoryEntry } from '../../generated/api/model';
import { queryClient } from '../../queryClient';
import { useAuth } from '@context/AuthContext';
import BreadcrumbNav from '../common/BreadcrumbNav';
import PageNav from '@components/common/PageNav';
import HistoryIcon from '@mui/icons-material/History';
import ReadingHistoryCard from '../common/novelcardtypes/ReadingHistoryCard';
import LoginRequiredPanel from '@components/common/LoginRequiredPanel';
import ConfirmDialog from '@components/common/ConfirmDialog';
import { useTranslation } from 'react-i18next';

const ReadingHistoryPage: React.FC = () => {
  const { t } = useTranslation();
  const [page, setPage] = useState(1);
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [itemToDelete, setItemToDelete] = useState<ReadingHistoryEntry | null>(null);
  const theme = useTheme();
  const { isAuthenticated } = useAuth();
  const isMobile = useMediaQuery(theme.breakpoints.down('sm'));

  // Each page is its own cached query: a page change shows the spinner until that page answers.
  const history = useUsersReadingHistoryRetrieve(
    { page, page_size: 24 },
    { query: { enabled: isAuthenticated, select: (response) => response.data } },
  );
  const historyItems = history.data?.results ?? [];
  const totalPages = history.data?.total_pages ?? 1;
  const loading = history.isPending;

  const deleteEntry = useUsersReadingHistoryDeleteDestroy({
    mutation: {
      onSuccess: () => {
        void queryClient.invalidateQueries({ queryKey: ['/users/reading-history/'] });
        closeDeleteDialog();
      },
      onError: (err) => console.error('Error deleting reading history:', err),
    },
  });
  const error = history.isError ? t('history.loadFailed') : deleteEntry.isError ? t('history.deleteFailed') : null;

  const handlePageChange = (value: number) => {
    setPage(value);
    window.scrollTo(0, 0);
  };

  const openDeleteDialog = (item: ReadingHistoryEntry) => {
    setItemToDelete(item);
    setDeleteDialogOpen(true);
  };

  const closeDeleteDialog = () => {
    setDeleteDialogOpen(false);
    setItemToDelete(null);
  };

  const confirmDelete = () => {
    const historyId = itemToDelete?.reading_history?.id;
    if (historyId) deleteEntry.mutate({ historyId });
  };

  if (!isAuthenticated) {
    return (
      <LoginRequiredPanel
        icon={HistoryIcon}
        title={t('history.headingLoggedOut')}
        description={t('history.needLogin')}
        hint={t('history.loginPrompt')}
      />
    );
  }

  const emptyText = { title: t('history.empty'), hint: t('history.emptyHint') };

  return (
    <Box sx={{ px: { xs: 2, sm: 3 } }}>
      <BreadcrumbNav
        items={[
          {
            label: t('history.heading'),
            icon: <HistoryIcon fontSize="inherit" />
          }
        ]}
      />

      <Typography variant="h4" component="h1" gutterBottom>
        {t('history.heading')}
      </Typography>

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', my: 4 }}>
          <CircularProgress />
        </Box>
      ) : error ? (
        <Alert severity="error" sx={{ my: 2 }}>
          {error}
        </Alert>
      ) : historyItems.length === 0 ? (
        <Paper
          elevation={2}
          sx={{
            p: 4,
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            gap: 2,
            my: 4
          }}
        >
          <Typography variant="h6" align="center" sx={{
            color: "text.secondary"
          }}>
            {emptyText.title}
          </Typography>
          <Typography variant="body2" align="center" sx={{
            color: "text.secondary"
          }}>
            {emptyText.hint}
          </Typography>
        </Paper>
      ) : (
        <>
          <Box sx={{ mt: 2, mb: 4 }}>
            <Grid container spacing={2}>
              {historyItems.map((item) => (
                <Grid key={`read-${item.id}`} size={12}>
                  <ReadingHistoryCard
                    novel={item}
                    onDelete={() => openDeleteDialog(item)}
                  />
                </Grid>
              ))}
            </Grid>
          </Box>

          <PageNav
            page={page}
            totalPages={totalPages}
            onChange={handlePageChange}
            size={isMobile ? 'small' : 'medium'}
            sx={{ my: 4 }}
          />
        </>
      )}

      {/* Delete Confirmation Dialog */}
      <ConfirmDialog
        open={deleteDialogOpen}
        title={t('history.removeTitle')}
        message={t('history.removeBody')}
        confirmLabel={t('common.delete')}
        confirmColor="error"
        onConfirm={confirmDelete}
        onClose={closeDeleteDialog}
      />
    </Box>
  );
};

export default ReadingHistoryPage;
