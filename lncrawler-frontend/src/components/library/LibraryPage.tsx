import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Box,
  Typography,
  Grid as Grid,
  Alert,
  CircularProgress,
  Paper,
  Divider,
  TextField,
  InputAdornment,
  MenuItem,
  Button,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  IconButton,
  Menu,
  Tooltip,
  ListItemIcon,
  ListItemText,
  Fade,
  useMediaQuery,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import {
  DndContext,
  DragOverlay,
  closestCenter,
  pointerWithin,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  type CollisionDetection,
  type DragEndEvent,
  type DragStartEvent,
} from '@dnd-kit/core';
import {
  arrayMove,
  SortableContext,
  sortableKeyboardCoordinates,
  rectSortingStrategy,
} from '@dnd-kit/sortable';
import SearchIcon from '@mui/icons-material/Search';
import LibraryBooksIcon from '@mui/icons-material/LibraryBooks';
import UploadFileIcon from '@mui/icons-material/UploadFile';
import MenuIcon from '@mui/icons-material/Menu';
import DoneAllIcon from '@mui/icons-material/DoneAll';
import CloseIcon from '@mui/icons-material/Close';
import FolderIcon from '@mui/icons-material/Folder';
import FolderOffIcon from '@mui/icons-material/FolderOff';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutlined';
import { Link as RouterLink } from 'react-router-dom';
import { buildLibraryParams, LibrarySort, LIBRARY_SORTS } from '@services/user.service';
import {
  getUsersBookmarksNovelsRetrieveQueryKey,
  useUsersBookmarksNovelsRemoveDestroy,
  useUsersBookmarksNovelsRetrieve,
  useUsersLibraryFoldersCreate,
  useUsersLibraryFoldersDestroy,
  useUsersLibraryFoldersUpdate,
  useUsersLibraryItemsPartialUpdate,
  useUsersLibraryReorderCreate,
} from '../../generated/api/endpoints/users/users';
import { useNovelsRateCreate } from '../../generated/api/endpoints/novels/novels';
import LibraryNovelCard from '@components/library/LibraryNovelCard';
import LibraryFolderBar from '@components/library/LibraryFolderBar';
import LibrarySortSelect from '@components/common/LibrarySortSelect';
import PageNav from '@components/common/PageNav';
import type { LibraryFolder, NovelLibrary as LibraryNovel } from '../../generated/api/model';
import { useAuth } from '@context/AuthContext';
import { useLanguage } from '@context/LanguageContext';
import { useUrlListState, useUrlSearch } from '@utils/useUrlListState';
import { getNovelDisplayTitle } from '@utils/Misc';
import defaultCover from '@assets/default-cover.jpg';
import BreadcrumbNav from '../common/BreadcrumbNav';
import NovelRecommendation from '@components/common/NovelRecommendation';
import ConfirmDialog from '@components/common/ConfirmDialog';
import LoginRequiredPanel from '@components/common/LoginRequiredPanel';
import { invalidateBookmarkQueries } from '@components/common/bookmarkQueries';
import { invalidateNovelQueries } from '../../queryClient';
import {
  inView,
  invalidateLibraryLists,
  patchLibraryLists,
  restoreLibraryLists,
  selectLibraryPage,
  setLibraryOrder,
  snapshotLibraryLists,
} from './libraryCache';
import { useTranslation } from 'react-i18next';

const bookmarkId = (novel: LibraryNovel) => novel.bookmark_id || novel.id;

const LibraryPage: React.FC = () => {
  const { t } = useTranslation();
  const theme = useTheme();
  const { isAuthenticated } = useAuth();
  const { contentLanguages, languageFilterEnabled } = useLanguage();

  // Folder, sort and search live in the URL so a view survives back/forward and reloads.
  // The search input is mirrored to `q` after a debounce, so the URL value is the debounced one.
  const { searchParams, setParams } = useUrlListState();
  const [search, setSearch] = useUrlSearch('q');
  const debouncedSearch = searchParams.get('q') || '';
  const folder = searchParams.get('folder') || 'all';
  const sortParam = searchParams.get('sort') as LibrarySort | null;
  const sort: LibrarySort = sortParam && LIBRARY_SORTS.includes(sortParam) ? sortParam : 'custom';

  const [page, setPage] = useState(1);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [selectMode, setSelectMode] = useState(false);
  const [activeDragIds, setActiveDragIds] = useState<string[]>([]);
  const [bulkMenuAnchor, setBulkMenuAnchor] = useState<null | HTMLElement>(null);
  const [headerMenuAnchor, setHeaderMenuAnchor] = useState<null | HTMLElement>(null);

  const [noteDialog, setNoteDialog] = useState<{ open: boolean; novel: LibraryNovel | null; value: string }>({
    open: false,
    novel: null,
    value: '',
  });
  const [folderDialog, setFolderDialog] = useState<{ open: boolean; folder: LibraryFolder | null; value: string }>({
    open: false,
    folder: null,
    value: '',
  });
  const [deleteFolder, setDeleteFolder] = useState<LibraryFolder | null>(null);
  const [removeConfirm, setRemoveConfirm] = useState<string[] | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const lastSelectedIndexRef = useRef<number | null>(null);
  const activeDragIdsRef = useRef<string[]>([]);

  // Touch-only devices: no drag-and-drop reordering, so long press is free to select.
  const isTouchOnly = useMediaQuery('(hover: none) and (pointer: coarse)');

  const clearSelection = () => {
    setSelectedIds(new Set());
    setSelectMode(false);
    lastSelectedIndexRef.current = null;
  };

  // A new view (folder, sort, search) starts at its first page with nothing selected.
  const startNewView = () => {
    setPage(1);
    clearSelection();
  };
  // The search applies after its debounce, so the reset follows the debounced value.
  useEffect(() => {
    setPage(1);
    setSelectedIds(new Set());
    setSelectMode(false);
    lastSelectedIndexRef.current = null;
  }, [debouncedSearch]);
  const setFolder = (value: string) => {
    startNewView();
    setParams({ folder: value === 'all' ? null : value }, { replace: true });
  };
  const setSort = (value: LibrarySort) => {
    startNewView();
    setParams({ sort: value === 'custom' ? null : value }, { replace: true });
  };

  const canReorder = sort === 'custom' && folder === 'all' && !debouncedSearch && !isTouchOnly;
  const selectionActive = selectMode || selectedIds.size > 0;

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 8 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates })
  );

  const collisionDetection: CollisionDetection = useCallback((args) => {
    const collisions = pointerWithin(args);
    const list = collisions.length ? collisions : closestCenter(args);
    const folderHits = list.filter((c) => String(c.id).startsWith('folder:'));
    if (folderHits.length) {
      const chip = folderHits.find((c) => String(c.id) !== 'folder:zone');
      return [chip ?? folderHits[0]];
    }
    return list;
  }, []);

  const languages = languageFilterEnabled ? contentLanguages : [];
  const listParams = buildLibraryParams({
    page,
    pageSize: 24,
    search: debouncedSearch,
    folder,
    sort,
    languages,
  });
  const listKey = getUsersBookmarksNovelsRetrieveQueryKey(listParams);
  const listQuery = useUsersBookmarksNovelsRetrieve(listParams, {
    query: { enabled: isAuthenticated, select: selectLibraryPage },
  });
  // The "All" count. While the user sits on All this is the same cached query as the list.
  const allQuery = useUsersBookmarksNovelsRetrieve(
    buildLibraryParams({ page: 1, pageSize: 24, folder: 'all', sort, languages }),
    { query: { enabled: isAuthenticated, select: selectLibraryPage } },
  );
  const allCount = allQuery.data?.count ?? 0;

  const items = useMemo(() => listQuery.data?.results ?? [], [listQuery.data]);
  const folders = useMemo<LibraryFolder[]>(() => [...(listQuery.data?.folders ?? [])], [listQuery.data]);
  const recommendations = listQuery.data?.recommendations ?? [];
  const totalPages = listQuery.data?.total_pages ?? 1;
  const loading = listQuery.isPending;
  const error = listQuery.isError ? t('library.loadFailed') : null;

  const { mutateAsync: rateNovelAsync } = useNovelsRateCreate();
  const { mutateAsync: updateItemAsync } = useUsersLibraryItemsPartialUpdate();
  const { mutateAsync: reorderAsync } = useUsersLibraryReorderCreate();
  const { mutateAsync: removeBookmarkAsync } = useUsersBookmarksNovelsRemoveDestroy();
  const { mutateAsync: createFolderAsync } = useUsersLibraryFoldersCreate();
  const { mutateAsync: updateFolderAsync } = useUsersLibraryFoldersUpdate();
  const { mutateAsync: destroyFolderAsync } = useUsersLibraryFoldersDestroy();

  // Keyboard: Ctrl/Cmd+A selects everything, Escape clears.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable)
      ) {
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a') {
        event.preventDefault();
        setSelectMode(true);
        setSelectedIds(new Set(items.map(bookmarkId)));
      } else if (event.key === 'Escape') {
        setSelectedIds(new Set());
        setSelectMode(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [items]);

  const handlePageChange = (value: number) => {
    setPage(value);
    clearSelection();
    window.scrollTo(0, 0);
  };

  const handleRate = async (novel: LibraryNovel, value: number | null) => {
    if (!value) return;
    try {
      const { data: response } = await rateNovelAsync({ novelSlug: novel.slug, data: { rating: value } });
      patchLibraryLists((page) => ({
        ...page,
        results: page.results.map((item) =>
          item.id === novel.id ? { ...item, user_rating: response.user_rating } : item
        ),
      }));
      void invalidateNovelQueries(novel.slug);
    } catch (err) {
      console.error('Error rating novel:', err);
    }
  };

  const toggleSelect = useCallback(
    (novel: LibraryNovel, { shiftKey }: { shiftKey: boolean }) => {
      const id = bookmarkId(novel);
      const index = items.findIndex((n) => bookmarkId(n) === id);
      setSelectedIds((prev) => {
        const next = new Set(prev);
        if (shiftKey && lastSelectedIndexRef.current !== null && index !== -1) {
          const [start, end] = [lastSelectedIndexRef.current, index].sort((a, b) => a - b);
          for (let i = start; i <= end; i += 1) next.add(bookmarkId(items[i]));
          return next;
        }
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
      lastSelectedIndexRef.current = index !== -1 ? index : lastSelectedIndexRef.current;
    },
    [items]
  );

  // Moves are shown at once: the cached lists are patched, rolled back if the server refuses.
  const moveItems = useCallback(
    async (ids: string[], toFolderId: string | null) => {
      const idSet = new Set(ids);
      const moving = items.filter((n) => idSet.has(bookmarkId(n)) && (n.folder || null) !== toFolderId);
      if (!moving.length) return;
      const movingIds = new Set(moving.map(bookmarkId));
      const folderName = toFolderId ? folders.find((f) => f.id === toFolderId)?.name ?? null : null;
      const snapshot = snapshotLibraryLists();

      patchLibraryLists((page, params) => ({
        ...page,
        results: page.results
          .map((n) => (movingIds.has(bookmarkId(n)) ? { ...n, folder: toFolderId, folder_name: folderName } : n))
          .filter((n) => inView(params.folder, n.folder)),
        folders: page.folders?.map((f) => {
          const leaving = moving.filter((n) => (n.folder || null) === f.id).length;
          const arriving = toFolderId === f.id ? moving.length : 0;
          return { ...f, count: Math.max(0, f.count - leaving + arriving) };
        }),
      }));

      try {
        await Promise.all(
          moving
            .filter((n) => n.bookmark_id)
            .map((n) => updateItemAsync({ bookmarkId: n.bookmark_id as string, data: { folder: toFolderId } }))
        );
      } catch (err) {
        console.error('Error moving library items:', err);
        restoreLibraryLists(snapshot);
        setActionError(t('library.loadFailed'));
      } finally {
        void invalidateLibraryLists();
      }
    },
    [items, folders, updateItemAsync, t]
  );

  const removeItems = useCallback(
    async (ids: string[]) => {
      const idSet = new Set(ids);
      const removing = items.filter((n) => idSet.has(bookmarkId(n)));
      if (!removing.length) return;
      const removedIds = new Set(removing.map(bookmarkId));
      const snapshot = snapshotLibraryLists();

      patchLibraryLists((page, params) => ({
        ...page,
        results: page.results.filter((n) => !removedIds.has(bookmarkId(n))),
        count: Math.max(0, page.count - removing.filter((n) => inView(params.folder, n.folder)).length),
        folders: page.folders?.map((f) => ({
          ...f,
          count: Math.max(0, f.count - removing.filter((n) => (n.folder || null) === f.id).length),
        })),
      }));
      clearSelection();

      try {
        await Promise.all(removing.map((n) => removeBookmarkAsync({ novelSlug: n.slug })));
      } catch (err) {
        console.error('Error removing library items:', err);
        restoreLibraryLists(snapshot);
        setActionError(t('library.loadFailed'));
      } finally {
        removing.forEach((n) => invalidateBookmarkQueries(n.slug));
      }
    },
    [items, removeBookmarkAsync, t]
  );

  const handleDragStart = (event: DragStartEvent) => {
    const id = String(event.active.id);
    const ids = selectedIds.has(id) && selectedIds.size > 1 ? [...selectedIds] : [id];
    activeDragIdsRef.current = ids;
    setActiveDragIds(ids);
  };

  const handleDragEnd = async (event: DragEndEvent) => {
    const dragIds = activeDragIdsRef.current;
    activeDragIdsRef.current = [];
    setActiveDragIds([]);
    const { active, over } = event;
    if (!over) return;

    const overId = String(over.id);
    if (overId.startsWith('folder:')) {
      const target = overId.slice('folder:'.length);
      if (target === 'zone') return;
      const toFolderId = target === 'unfiled' || target === 'all' ? null : target;
      await moveItems(dragIds, toFolderId);
      return;
    }

    if (!canReorder || dragIds.length !== 1 || active.id === over.id) return;
    const oldIndex = items.findIndex((item) => bookmarkId(item) === active.id);
    const newIndex = items.findIndex((item) => bookmarkId(item) === over.id);
    if (oldIndex === -1 || newIndex === -1) return;

    const reordered = arrayMove(items, oldIndex, newIndex);
    const snapshot = snapshotLibraryLists();
    setLibraryOrder(listKey, reordered);
    try {
      await reorderAsync({
        data: reordered
          .filter((item) => item.bookmark_id)
          .map((item, index) => ({ id: item.bookmark_id as string, position: index })),
      });
    } catch (err) {
      console.error('Error reordering library:', err);
      restoreLibraryLists(snapshot);
    } finally {
      void invalidateLibraryLists();
    }
  };

  const handleNoteSave = async () => {
    if (!noteDialog.novel?.bookmark_id) return;
    try {
      await updateItemAsync({ bookmarkId: noteDialog.novel.bookmark_id, data: { note: noteDialog.value } });
      setNoteDialog({ open: false, novel: null, value: '' });
      void invalidateLibraryLists();
    } catch (err) {
      console.error('Error saving note:', err);
    }
  };

  const handleSaveFolder = async () => {
    const name = folderDialog.value.trim();
    if (!name) return;
    try {
      if (folderDialog.folder) {
        await updateFolderAsync({ folderId: folderDialog.folder.id, data: { name } });
      } else {
        await createFolderAsync({ data: { name } });
      }
      setFolderDialog({ open: false, folder: null, value: '' });
      void invalidateLibraryLists();
    } catch (err) {
      console.error('Error saving folder:', err);
    }
  };

  const handleDeleteFolder = async () => {
    if (!deleteFolder) return;
    try {
      await destroyFolderAsync({ folderId: deleteFolder.id });
      if (folder === deleteFolder.id) setFolder('all');
      setDeleteFolder(null);
      void invalidateLibraryLists();
    } catch (err) {
      console.error('Error deleting folder:', err);
    }
  };

  const activeNovel = useMemo(
    () => items.find((n) => bookmarkId(n) === activeDragIds[0]) || null,
    [items, activeDragIds]
  );

  if (!isAuthenticated) {
    return (
      <LoginRequiredPanel
        icon={LibraryBooksIcon}
        title={t('library.headingLoggedOut')}
        description={t('library.needLogin')}
        hint={t('library.loginPrompt')}
      />
    );
  }

  const grid = (
    <Grid container spacing={{ xs: 1.5, md: 2 }}>
      {items.map((novel) => (
        <Grid key={novel.id} size={{ xs: 6, sm: 4, md: 3, lg: 2 }}>
          <LibraryNovelCard
            novel={novel}
            editable
            selectable
            selected={selectedIds.has(bookmarkId(novel))}
            selectionActive={selectionActive}
            onToggleSelect={toggleSelect}
            sortable={canReorder}
            draggable={!isTouchOnly}
            onLongPress={(n) => {
              if (!selectedIds.has(bookmarkId(n))) toggleSelect(n, { shiftKey: false });
              setSelectMode(true);
            }}
            onRate={(novel, value) => void handleRate(novel, value)}
            onEditNote={(n) => setNoteDialog({ open: true, novel: n, value: n.note || '' })}
            onMove={(n, f) => void moveItems([bookmarkId(n)], f)}
            onRemove={(n) => setRemoveConfirm([bookmarkId(n)])}
            folders={folders}
          />
        </Grid>
      ))}
    </Grid>
  );

  return (
    <Box sx={{ px: { xs: 2, sm: 3 }, pb: selectedIds.size > 0 ? 10 : 0 }}>
      <BreadcrumbNav
        items={[{ label: t('header.library'), icon: <LibraryBooksIcon fontSize="inherit" /> }]}
      />

      <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, flexWrap: 'wrap', mb: 1 }}>
        <Typography variant="h4" component="h1" sx={{ flex: 1 }}>
          {t('library.yourLibrary')}
        </Typography>
        <Tooltip title={t('library.moreActions')}>
          <IconButton
            onClick={(e) => setHeaderMenuAnchor(e.currentTarget)}
            aria-label={t('library.moreActions')}
          >
            <MenuIcon />
          </IconButton>
        </Tooltip>
      </Box>
      <Menu
        anchorEl={headerMenuAnchor}
        open={Boolean(headerMenuAnchor)}
        onClose={() => setHeaderMenuAnchor(null)}
      >
        <MenuItem
          component={RouterLink}
          to="/import"
          onClick={() => setHeaderMenuAnchor(null)}
        >
          <ListItemIcon><UploadFileIcon fontSize="small" /></ListItemIcon>
          <ListItemText>{t('importNu.linkFromLibrary')}</ListItemText>
        </MenuItem>
      </Menu>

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
        <LibrarySortSelect value={sort} onChange={setSort} />
        <Button
          variant={selectMode ? 'contained' : 'outlined'}
          startIcon={<DoneAllIcon />}
          onClick={() => {
            if (selectMode) clearSelection();
            else setSelectMode(true);
          }}
        >
          {t('library.select')}
        </Button>
      </Box>

      {actionError && (
        <Alert severity="error" onClose={() => setActionError(null)} sx={{ mb: 2 }}>
          {actionError}
        </Alert>
      )}

      <DndContext
        sensors={sensors}
        collisionDetection={collisionDetection}
        onDragStart={handleDragStart}
        onDragEnd={(event) => void handleDragEnd(event)}
        onDragCancel={() => {
          activeDragIdsRef.current = [];
          setActiveDragIds([]);
        }}
      >
        <LibraryFolderBar
          folders={folders}
          totalCount={allCount}
          selected={folder}
          onSelect={setFolder}
          editable
          dragActive={activeDragIds.length > 0}
          onCreate={() => setFolderDialog({ open: true, folder: null, value: '' })}
          onRename={(value) => setFolderDialog({ open: true, folder: value, value: value.name })}
          onDelete={(value) => setDeleteFolder(value)}
        />
        <Divider sx={{ mb: 2 }} />
        {loading ? (
          <Box sx={{ display: 'flex', justifyContent: 'center', my: 4 }}>
            <CircularProgress />
          </Box>
        ) : error ? (
          <Alert severity="error" sx={{ my: 2 }}>
            {error}
          </Alert>
        ) : items.length === 0 ? (
          <Paper sx={{ p: 4, textAlign: 'center', my: 4 }}>
            <Typography variant="h6" align="center" color="text.secondary">
              {t('library.empty')}
            </Typography>
            <Typography variant="body2" align="center" color="text.secondary">
              {t('library.emptyHint')}
            </Typography>
          </Paper>
        ) : canReorder ? (
          <SortableContext items={items.map(bookmarkId)} strategy={rectSortingStrategy}>
            {grid}
          </SortableContext>
        ) : (
          grid
        )}

        <PageNav
          page={page}
          totalPages={totalPages}
          onChange={handlePageChange}
          size="small"
          sx={{ my: 4 }}
        />

        <DragOverlay dropAnimation={null}>
          {activeNovel && (
            <Box
              sx={{
                position: 'relative',
                width: 110,
                borderRadius: 2,
                overflow: 'hidden',
                boxShadow: 12,
                transform: 'rotate(3deg)',
                opacity: 0.95,
              }}
            >
              <Box
                component="img"
                src={activeNovel.reading_source?.cover_min_url || activeNovel.suggested_source?.cover_min_url || defaultCover}
                alt=""
                width={200}
                height={300}
                sx={{ width: '100%', display: 'block', aspectRatio: '2/3', objectFit: 'cover' }}
              />
              {activeDragIds.length > 1 && (
                <Box
                  sx={{
                    position: 'absolute',
                    top: 4,
                    right: 4,
                    bgcolor: 'primary.main',
                    color: 'primary.contrastText',
                    borderRadius: '50%',
                    width: 24,
                    height: 24,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontSize: '0.75rem',
                    fontWeight: 'bold',
                  }}
                >
                  {activeDragIds.length}
                </Box>
              )}
            </Box>
          )}
        </DragOverlay>
      </DndContext>

      {recommendations.length > 0 && !debouncedSearch && folder === 'all' && (
        <>
          <Divider sx={{ my: 6 }} />
          <Typography variant="h5" sx={{ mb: 2 }}>{t('library.recommended')}</Typography>
          <NovelRecommendation
            similarNovels={recommendations.map((novel) => ({ ...novel, similarity: 0 }))}
            loading={false}
          />
        </>
      )}

      {/* Floating bulk-action bar */}
      <Fade in={selectedIds.size > 0} mountOnEnter unmountOnExit>
        <Paper
          elevation={8}
          sx={{
            position: 'fixed',
            bottom: 24,
            left: '50%',
            transform: 'translateX(-50%)',
            zIndex: theme.zIndex.snackbar,
            display: 'flex',
            alignItems: 'center',
            gap: 1,
            px: 2,
            py: 1,
            borderRadius: 5,
          }}
        >
          <Typography variant="subtitle2" sx={{ mr: 1 }}>
            {t('library.selectedCount', { count: selectedIds.size })}
          </Typography>
          <Button
            variant="contained"
            size="small"
            startIcon={<FolderIcon />}
            onClick={(e) => setBulkMenuAnchor(e.currentTarget)}
          >
            {t('library.moveTo')}
          </Button>
          <Button
            color="error"
            size="small"
            startIcon={<DeleteOutlineIcon />}
            onClick={() => setRemoveConfirm([...selectedIds])}
          >
            {t('library.removeFromLibrary')}
          </Button>
          <IconButton size="small" onClick={clearSelection} aria-label={t('library.clearSelection')}>
            <CloseIcon fontSize="small" />
          </IconButton>
        </Paper>
      </Fade>

      <Menu
        anchorEl={bulkMenuAnchor}
        open={Boolean(bulkMenuAnchor)}
        onClose={() => setBulkMenuAnchor(null)}
      >
        {folders.map((f) => (
          <MenuItem
            key={f.id}
            onClick={() => {
              const ids = [...selectedIds];
              setBulkMenuAnchor(null);
              void moveItems(ids, f.id);
            }}
          >
            <FolderIcon fontSize="small" sx={{ mr: 1 }} />
            {f.name}
          </MenuItem>
        ))}
        <Divider />
        <MenuItem
          onClick={() => {
            const ids = [...selectedIds];
            setBulkMenuAnchor(null);
            void moveItems(ids, null);
          }}
        >
          <FolderOffIcon fontSize="small" sx={{ mr: 1 }} />
          {t('library.unfiled')}
        </MenuItem>
        <MenuItem
          onClick={() => {
            setBulkMenuAnchor(null);
            setFolderDialog({ open: true, folder: null, value: '' });
          }}
        >
          {t('library.newFolder')}
        </MenuItem>
      </Menu>

      {/* Note dialog */}
      <Dialog
        open={noteDialog.open}
        onClose={() => setNoteDialog({ open: false, novel: null, value: '' })}
        fullWidth
        maxWidth="sm"
      >
        <DialogTitle>{noteDialog.novel ? getNovelDisplayTitle(noteDialog.novel) : undefined}</DialogTitle>
        <DialogContent>
          <TextField
            autoFocus
            margin="dense"
            fullWidth
            multiline
            rows={4}
            label={t('library.noteLabel')}
            value={noteDialog.value}
            onChange={(e) => setNoteDialog((prev) => ({ ...prev, value: e.target.value }))}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setNoteDialog({ open: false, novel: null, value: '' })}>
            {t('common.cancel')}
          </Button>
          <Button variant="contained" onClick={() => void handleNoteSave()}>{t('common.save')}</Button>
        </DialogActions>
      </Dialog>

      {/* Folder dialog */}
      <Dialog open={folderDialog.open} onClose={() => setFolderDialog({ open: false, folder: null, value: '' })} fullWidth maxWidth="xs">
        <DialogTitle>{folderDialog.folder ? t('library.renameFolder') : t('library.newFolder')}</DialogTitle>
        <DialogContent>
          <TextField
            autoFocus
            margin="dense"
            fullWidth
            label={t('library.folderName')}
            value={folderDialog.value}
            onChange={(e) => setFolderDialog((prev) => ({ ...prev, value: e.target.value }))}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setFolderDialog({ open: false, folder: null, value: '' })}>{t('common.cancel')}</Button>
          <Button variant="contained" onClick={() => void handleSaveFolder()} disabled={!folderDialog.value.trim()}>
            {t('common.save')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Delete folder confirmation */}
      <ConfirmDialog
        open={Boolean(deleteFolder)}
        title={t('library.deleteFolderTitle')}
        message={t('library.deleteFolderBody', { name: deleteFolder?.name })}
        confirmLabel={t('common.delete')}
        confirmColor="error"
        onConfirm={() => void handleDeleteFolder()}
        onClose={() => setDeleteFolder(null)}
      />

      {/* Remove from library confirmation */}
      <ConfirmDialog
        open={Boolean(removeConfirm)}
        title={t('library.removeConfirmTitle')}
        message={t('library.removeConfirmBody', { count: removeConfirm?.length ?? 0 })}
        confirmLabel={t('common.delete')}
        confirmColor="error"
        onConfirm={() => {
          const ids = removeConfirm ?? [];
          setRemoveConfirm(null);
          void removeItems(ids);
        }}
        onClose={() => setRemoveConfirm(null)}
      />
    </Box>
  );
};

export default LibraryPage;
