import { useState } from 'react';
import { TextField, Button, Box, Typography, Alert } from '@mui/material';
import { useTranslation } from 'react-i18next';
import { useDownloaderDownloadStartDirectCreate, useDownloaderSearchStartCreate } from '../../generated/api/endpoints/downloader/downloader';
import { getApiErrorMessage } from '@utils/apiError';
import { useNavigate } from 'react-router-dom';

const SearchForm = () => {
  const { t } = useTranslation();
  const [query, setQuery] = useState('');
  const [tooShort, setTooShort] = useState(false);
  const navigate = useNavigate();
  const startDirect = useDownloaderDownloadStartDirectCreate();
  const startSearch = useDownloaderSearchStartCreate();
  const loading = startDirect.isPending || startSearch.isPending;
  const serverError = startDirect.error ?? startSearch.error;
  const error = tooShort ? t('downloader.queryTooShort') : serverError ? getApiErrorMessage(serverError, t, 'downloader.genericError') : null;

  // Helper function to check if input is a URL
  const isUrl = (text: string): boolean => {
    return text.trim().toLowerCase().startsWith('http');
  };

  const handleSearch = (e: React.FormEvent) => {
    e.preventDefault();

    if (!query || query.trim().length < 3) {
      setTooShort(true);
      return;
    }

    setTooShort(false);
    startDirect.reset();
    startSearch.reset();

    // If the query is a URL, start direct download instead of search
    if (isUrl(query)) {
      startDirect.mutate(
        { data: { novel_url: query } },
        { onSuccess: ({ data: response }) => void navigate(`/download/status/${response.id}`) },
      );
    } else {
      // Regular search flow
      startSearch.mutate(
        { data: { query } },
        { onSuccess: ({ data: response }) => void navigate(`/download/search/${response.id}`) },
      );
    }
  };

  return (
    <Box
      component="form"
      onSubmit={(e) => void handleSearch(e)}
      sx={{
        display: 'flex',
        flexDirection: 'column',
        gap: 1.5,
        maxWidth: 'sm',
        mx: 'auto',
      }}
    >
      <Typography variant="h6" component="h2" gutterBottom>
        {t('downloader.searchForNovel')}
      </Typography>

      {error && <Alert severity="error">{error}</Alert>}

      <TextField
        label={t('downloader.novelTitleOrUrl')}
        variant="outlined"
        fullWidth
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        disabled={loading}
        placeholder={t('downloader.titleOrUrlPlaceholder')}
      />

      <Button
        type="submit"
        variant="contained"
        color="primary"
        disabled={loading || query.length < 3}
      >
        {loading ? t('downloader.searching') : t('downloader.search')}
      </Button>
    </Box>
  );
};

export default SearchForm;
