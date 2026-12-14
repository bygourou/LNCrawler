import React, { useEffect, useState } from 'react';
import {
  Box,
  Grid as Grid,
  Alert,
  CircularProgress,
  TextField,
  InputAdornment,
  Divider,
} from '@mui/material';
import SearchIcon from '@mui/icons-material/Search';
import { DndContext } from '@dnd-kit/core';
import { useUsersProfileLibraryRetrieve } from '../../generated/api/endpoints/users/users';
import { buildLibraryParams, type LibrarySort } from '@services/user.service';
import LibraryNovelCard from '@components/library/LibraryNovelCard';
import LibraryFolderBar from '@components/library/LibraryFolderBar';
import LibrarySortSelect from '@components/common/LibrarySortSelect';
import PageNav from '@components/common/PageNav';
import type { LibraryFolder } from '../../generated/api/model';
import { useDebounce } from '@utils/useDebounce';
import { useTranslation } from 'react-i18next';

interface PublicLibraryTabProps {
  username: string;
  showNotes: boolean;
  showRatings: boolean;
}

const PublicLibraryTab: React.FC<PublicLibraryTabProps> = ({ username, showNotes, showRatings }) => {
  const { t } = useTranslation();

  const [page, setPage] = useState(1);
  const [folder, setFolder] = useState('all');
  const [sort, setSort] = useState<LibrarySort>('custom');
  const [search, setSearch] = useState('');
  const debouncedSearch = useDebounce(search);

  // A new folder or sort starts at its first page. A search does too, once debounced.
  const changeFolder = (value: string) => {
    setPage(1);
    setFolder(value);
  };
  const changeSort = (value: LibrarySort) => {
    setPage(1);
    setSort(value);
  };
  useEffect(() => {
    setPage(1);
  }, [debouncedSearch]);

  const listQuery = useUsersProfileLibraryRetrieve(
    username,
    buildLibraryParams({ page, search: debouncedSearch, folder, sort }),
    { query: { select: (response) => response.data } },
  );
  // The folder bar's "All" count: the unfiltered first page, which is the same cache entry as the list on All.
  const allQuery = useUsersProfileLibraryRetrieve(
    username,
    buildLibraryParams({ page: 1, folder: 'all' }),
    { query: { select: (response) => response.data } },
  );

  const items = listQuery.data?.results ?? [];
  const folders: LibraryFolder[] = [...(listQuery.data?.folders ?? [])];
  const totalPages = listQuery.data?.total_pages ?? 1;
  const allCount = allQuery.data?.count ?? 0;
  const loading = listQuery.isPending;

  return (
    <Box>
      {(!showNotes || !showRatings) && (
        <Alert severity="info" sx={{ mb: 2 }}>
          {t('library.mirrorHidden')}
        </Alert>
      )}

      <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', mb: 1 }}>
        <TextField
          size="small"
          placeholder={t('library.searchPlaceholder')}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          sx={{ flex: '1 1 240px', minWidth: 200 }}
          slotProps={{
            input: {
              startAdornment: (
                <InputAdornment position="start">
                  <SearchIcon fontSize="small" />
                </InputAdornment>
              ),
            },
          }}
        />
        <LibrarySortSelect value={sort} onChange={changeSort} showRating={showRatings} />
      </Box>

      <DndContext>
        <LibraryFolderBar
          folders={folders}
          totalCount={allCount}
          selected={folder}
          onSelect={changeFolder}
        />
      </DndContext>

      <Divider sx={{ mb: 2 }} />

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
          <CircularProgress />
        </Box>
      ) : items.length === 0 ? (
        <Alert severity="info">{t('profile.emptySection')}</Alert>
      ) : (
        <Grid container spacing={{ xs: 1.5, md: 2 }}>
          {items.map((novel) => (
            <Grid key={novel.id} size={{ xs: 6, sm: 4, md: 3, lg: 2 }}>
              <LibraryNovelCard
                novel={novel}
                editable={false}
                showRating={showRatings}
                showNote={showNotes}
              />
            </Grid>
          ))}
        </Grid>
      )}

      <PageNav
        page={page}
        totalPages={totalPages}
        onChange={setPage}
        size="small"
        sx={{ my: 4 }}
      />
    </Box>
  );
};

export default PublicLibraryTab;
