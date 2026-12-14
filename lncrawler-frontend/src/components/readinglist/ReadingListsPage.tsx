import { useState, Suspense } from 'react';
import { useUrlListState, useUrlSearch } from '@utils/useUrlListState';
import {
  Typography,
  Box,
  Grid,
  Alert, Button,
  Skeleton,
  TextField,
  InputAdornment
} from '@mui/material';
import { Link as RouterLink } from 'react-router-dom';
import { useListReadingListsSuspense, useReadingListsCreateCreate } from '../../generated/api/endpoints/reading-lists/reading-lists';
import AddIcon from '@mui/icons-material/Add';
import SearchIcon from '@mui/icons-material/Search';
import { useAuth } from '@context/AuthContext';
import { useTranslation } from 'react-i18next';
import PageNav from '@components/common/PageNav';
import ReadingListFormDialog from '@components/common/ReadingListFormDialog';
import ReadingListCard from './ReadingListCard';
import ReadingListErrorBoundary from './ReadingListErrorBoundary';
import { invalidateReadingListCollections } from './readingListQueries';

interface ResultsProps {
  page: number;
  search: string;
  isAuthenticated: boolean;
  onCreate: () => void;
  onPageChange: (value: number) => void;
}

// The results suspend on their own query, so the header and the search bar stay on screen while they load.
const ReadingListResults = ({ page, search, isAuthenticated, onCreate, onPageChange }: ResultsProps) => {
  const { t } = useTranslation();
  const { data: response } = useListReadingListsSuspense({ page, page_size: 20, search: search || undefined });
  const readingLists = response.data.results;
  const totalPages = response.data.total_pages;

  if (readingLists.length === 0) {
    return (
      <Box sx={{ textAlign: 'center', my: 4 }}>
        <Typography variant="h6">
          {search
            ? t('readingLists.noResultsQuery', { query: search })
            : t('readingLists.noResults')}
        </Typography>
        {isAuthenticated && !search && (
          <Button
            variant="contained"
            startIcon={<AddIcon />}
            onClick={onCreate}
            sx={{ mt: 2 }}
          >
            {t('readingLists.createFirst')}
          </Button>
        )}
        {!isAuthenticated && !search && (
          <Button
            variant="contained"
            component={RouterLink}
            to="/login"
            sx={{ mt: 2 }}
          >
            {t('readingLists.loginToCreate')}
          </Button>
        )}
      </Box>
    );
  }

  return (
    <>
      <Grid container spacing={3}>
        {readingLists.map((list) => (
          <Grid
            key={list.id}
            size={{
              xs: 12,
              sm: 6
            }}>
            <ReadingListCard list={list} />
          </Grid>
        ))}
      </Grid>

      <PageNav
        page={page}
        totalPages={totalPages}
        onChange={onPageChange}
        sx={{ mt: 4 }}
      />
    </>
  );
};

const ResultsSkeleton = () => (
  <Grid container spacing={3}>
    {[0, 1, 2, 3].map((index) => (
      <Grid key={index} size={{ xs: 12, sm: 6 }}>
        <Skeleton variant="rounded" height={140} />
      </Grid>
    ))}
  </Grid>
);

const ReadingListsPage = () => {
  const { searchParams, setParams } = useUrlListState();

  const searchQueryParam = searchParams.get('q') || '';
  const page = Number(searchParams.get('page')) || 1;

  const [createDialogOpen, setCreateDialogOpen] = useState(false);
  const [newListTitle, setNewListTitle] = useState('');
  const [newListDescription, setNewListDescription] = useState('');
  const [newListIsPublic, setNewListIsPublic] = useState(true);
  // The debounced search is mirrored into the URL so the query follows the URL.
  const [searchQuery, setSearchQuery] = useUrlSearch('q');
  const { isAuthenticated } = useAuth();
  const { t } = useTranslation();
  const createList = useReadingListsCreateCreate({ mutation: { onSuccess: invalidateReadingListCollections } });

  const handleCreateList = async () => {
    if (!newListTitle.trim()) return;

    try {
      await createList.mutateAsync({ data: { title: newListTitle, description: newListDescription, is_public: newListIsPublic } });
      setCreateDialogOpen(false);
      setNewListTitle('');
      setNewListDescription('');
      setNewListIsPublic(true);
    } catch (error) {
      console.error('Error creating reading list:', error);
    }
  };

  const handlePageChange = (value: number) => {
    setParams({ page: String(value) });
  };

  const handleSearchChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    setSearchQuery(event.target.value);
  };

  return (
    <Box sx={{ py: 2 }}>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 3 }}>
        <Typography variant="h4" component="h1">
          {t('readingLists.heading')}
        </Typography>
        {isAuthenticated && (
          <Button
            variant="contained"
            startIcon={<AddIcon />}
            onClick={() => setCreateDialogOpen(true)}
          >
            {t('readingLists.createList')}
          </Button>
        )}
      </Box>

      {/* Search Bar */}
      <Box sx={{ mb: 3 }}>
        <TextField
          fullWidth
          placeholder={t('readingLists.searchPlaceholder')}
          variant="outlined"
          value={searchQuery}
          onChange={handleSearchChange}
          slotProps={{
            input: {
              startAdornment: (
                <InputAdornment position="start">
                  <SearchIcon />
                </InputAdornment>
              ),
            }
          }}
        />
      </Box>

      {/* Keyed by the query, so a failed search does not stick when the user searches again */}
      <ReadingListErrorBoundary
        key={`${page}|${searchQueryParam}`}
        fallback={
          <Alert severity="error" sx={{ my: 4 }}>
            {t('readingLists.loadFailed')}
          </Alert>
        }
      >
        <Suspense fallback={<ResultsSkeleton />}>
          <ReadingListResults
            page={page}
            search={searchQueryParam}
            isAuthenticated={isAuthenticated}
            onCreate={() => setCreateDialogOpen(true)}
            onPageChange={handlePageChange}
          />
        </Suspense>
      </ReadingListErrorBoundary>

      {/* Create New List Dialog */}
      <ReadingListFormDialog
        open={createDialogOpen}
        heading={t('readingLists.createTitle')}
        submitLabel={t('readingLists.create')}
        title={newListTitle}
        description={newListDescription}
        isPublic={newListIsPublic}
        onTitleChange={setNewListTitle}
        onDescriptionChange={setNewListDescription}
        onIsPublicChange={setNewListIsPublic}
        onSubmit={() => void handleCreateList()}
        onClose={() => setCreateDialogOpen(false)}
      />
    </Box>
  );
};

export default ReadingListsPage;
