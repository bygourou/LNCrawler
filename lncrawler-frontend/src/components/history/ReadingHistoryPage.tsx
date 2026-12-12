import React, { useState, useEffect } from 'react';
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
import { userService } from '@services/user.service';
import { Novel } from '@models/novels_types';
import { useAuth } from '@context/AuthContext';
import BreadcrumbNav from '../common/BreadcrumbNav';
import PageNav from '@components/common/PageNav';
import HistoryIcon from '@mui/icons-material/History';
import ReadingHistoryCard from '../common/novelcardtypes/ReadingHistoryCard';
import LoginRequiredPanel from '@components/common/LoginRequiredPanel';
import ConfirmDialog from '@components/common/ConfirmDialog';
import { useTranslation } from 'react-i18next';

// A read entry is a novel card with the kind and the time of the last read.
interface ReadHistoryEntry extends Novel {
  kind: 'read';
  at: string;
}

interface ReadingHistoryResponse {
  count: number;
  total_pages: number;
  current_page: number;
  results: ReadHistoryEntry[];
}

const ReadingHistoryPage: React.FC = () => {
  const { t } = useTranslation();
  const [historyItems, setHistoryItems] = useState<ReadHistoryEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [itemToDelete, setItemToDelete] = useState<ReadHistoryEntry | null>(null);
  const theme = useTheme();
  const { isAuthenticated } = useAuth();
  const isMobile = useMediaQuery(theme.breakpoints.down('sm'));

  const fetchReadingHistory = async (pageNum = 1) => {
    try {
      setLoading(true);
      setError(null);
      const response: ReadingHistoryResponse = await userService.listReadingHistory(pageNum, 24);
      setHistoryItems(response.results);
      setTotalPages(response.total_pages);
      setPage(response.current_page);
    } catch (err) {
      console.error('Error fetching reading history:', err);
      setError(t('history.loadFailed'));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (isAuthenticated) {
      void fetchReadingHistory(page);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- t intentionally omitted; page/auth are the inputs
  }, [isAuthenticated, page]);

  const handlePageChange = (value: number) => {
    setPage(value);
    window.scrollTo(0, 0);
  };

  const openDeleteDialog = (item: ReadHistoryEntry) => {
    setItemToDelete(item);
    setDeleteDialogOpen(true);
  };

  const closeDeleteDialog = () => {
    setDeleteDialogOpen(false);
    setItemToDelete(null);
  };

  const confirmDelete = async () => {
    const target = itemToDelete;
    if (target) {
      try {
        if (target.reading_history) {
          await userService.deleteReadingHistory(target.reading_history.id);
          setHistoryItems(prevItems => prevItems.filter(item => item !== target));
        }
        closeDeleteDialog();
      } catch (err) {
        console.error('Error deleting reading history:', err);
        setError(t('history.deleteFailed'));
      }
    }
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
        onConfirm={() => void confirmDelete()}
        onClose={closeDeleteDialog}
      />
    </Box>
  );
};

export default ReadingHistoryPage;
