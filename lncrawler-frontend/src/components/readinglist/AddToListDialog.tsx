import React, { useState } from 'react';
import {
  Box, Dialog, DialogTitle, DialogContent, List, ListItem, ListItemText,
  ListItemButton, DialogActions, TextField, CircularProgress, Typography,
  ListItemAvatar, Avatar, Tooltip, Button, IconButton
} from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import BookIcon from '@mui/icons-material/Book';
import {
  getGetReadingListQueryOptions,
  useReadingListsAddNovelCreate,
  useReadingListsCreateCreate,
  useReadingListsItemsRemoveDestroy,
} from '../../generated/api/endpoints/reading-lists/reading-lists';
import { useListUserReadingLists } from '../../generated/api/endpoints/users/users';
import { ReadingList } from '@models/readinglist_types';
import { useTranslation } from 'react-i18next';
import { queryClient } from '../../queryClient';
import { invalidateReadingListQueries } from './readingListQueries';

interface AddToListDialogProps {
  open: boolean;
  onClose: () => void;
  novelId: string;
  // Heading only: the source-facing title shown to the user.
  displayTitle: string;
}

const AddToListDialog: React.FC<AddToListDialogProps> = ({ open, onClose, novelId, displayTitle }) => {
  const { t } = useTranslation();
  const [newListTitle, setNewListTitle] = useState('');
  const [showCreateForm, setShowCreateForm] = useState(false);
  // Removing a novel first reads the list's detail to find the item: true while that runs.
  const [removing, setRemoving] = useState(false);

  const userListsQuery = useListUserReadingLists({ page: 1, page_size: 20 }, { query: { enabled: open } });
  const userLists: ReadingList[] = (userListsQuery.data?.data.results ?? []).filter(
    (list) => !list.user_role || list.user_role === 'owner' || list.user_role === 'editor'
  );

  const createList = useReadingListsCreateCreate({ mutation: { onSuccess: invalidateReadingListQueries } });
  const addNovel = useReadingListsAddNovelCreate({ mutation: { onSuccess: invalidateReadingListQueries } });
  const removeItem = useReadingListsItemsRemoveDestroy({ mutation: { onSuccess: invalidateReadingListQueries } });

  const loading = userListsQuery.isPending || removing || createList.isPending || addNovel.isPending;

  const handleClose = () => {
    setShowCreateForm(false);
    setNewListTitle('');
    onClose();
  };

  const addNovelToList = async (listId: string) => {
    try {
      await addNovel.mutateAsync({ listId, data: { novel_id: novelId } });
      return true;
    } catch (error) {
      console.error('Error adding novel to list:', error);
      return false;
    }
  };

  const handleCreateList = async () => {
    if (!newListTitle.trim()) return;

    try {
      const { data: newList } = await createList.mutateAsync({ data: { title: newListTitle, is_public: true } });
      await addNovelToList(newList.id);
      handleClose();
    } catch (error) {
      console.error('Error creating list:', error);
    }
  };

  const handleAddToList = async (listId: string) => {
    const success = await addNovelToList(listId);
    if (success) {
      handleClose();
    }
  };

  const handleRemoveFromList = async (e: React.MouseEvent, listId: string) => {
    e.stopPropagation();
    e.preventDefault();

    // The list card's items_ids say whether the novel is in the list at all: no detail read when it is not
    const list = userLists.find(l => l.id === listId);
    if (list && !isNovelInList(list)) return;

    setRemoving(true);
    try {
      // The list card carries no item IDs: read the detail, not a cached copy, to find the novel's item ID
      const { data: listDetails } = await queryClient.fetchQuery({ ...getGetReadingListQueryOptions(listId), staleTime: 0 });
      const item = listDetails.items.find(item => item.novel.id === novelId);
      if (item) {
        await removeItem.mutateAsync({ listId, itemId: item.id });
      }
    } catch (error) {
      console.error('Error removing novel from list:', error);
    } finally {
      setRemoving(false);
    }
  };

  const isNovelInList = (list: ReadingList) => {
    return list.items_ids?.includes(novelId) ?? false;
  };

  return (
    <Dialog open={open} onClose={handleClose} fullWidth maxWidth="xs">
      <DialogTitle>{t('addToList.dialogTitle', { title: displayTitle })}</DialogTitle>

      <DialogContent dividers>
        {loading ? (
          <Box sx={{ display: 'flex', justifyContent: 'center', p: 3 }}>
            <CircularProgress size={32} />
          </Box>
        ) : showCreateForm ? (
          <Box sx={{ p: 1 }}>
            <TextField
              autoFocus
              fullWidth
              label={t('addToList.newListTitle')}
              value={newListTitle}
              onChange={(e) => setNewListTitle(e.target.value)}
              variant="outlined"
              margin="normal"
            />
            <Box sx={{ mt: 2, display: 'flex', justifyContent: 'flex-end' }}>
              <Button
                onClick={() => setShowCreateForm(false)}
                sx={{ mr: 1 }}
              >
                {t('common.cancel')}
              </Button>
              <Button
                variant="contained"
                onClick={() => void handleCreateList()}
                disabled={!newListTitle.trim()}
              >
                {t('addToList.createAndAdd')}
              </Button>
            </Box>
          </Box>
        ) : userLists.length === 0 ? (
          <Box sx={{ p: 2, textAlign: 'center' }}>
            <Typography variant="body1" gutterBottom>
              {t('addToList.noLists')}
            </Typography>
            <Button
              variant="contained"
              startIcon={<AddIcon />}
              onClick={() => setShowCreateForm(true)}
              sx={{ mt: 1 }}
            >
              {t('addToList.createFirst')}
            </Button>
          </Box>
        ) : (
          <>
            <List sx={{ pt: 0 }}>
              {userLists.map((list) => {
                const alreadyInList = isNovelInList(list);
                return (
                  <ListItem
                    disablePadding
                    key={list.id}
                    secondaryAction={
                      alreadyInList && (
                        <Tooltip title={t('addToList.removeTooltip')}>
                          <IconButton
                            edge="end"
                            onClick={(e) => void handleRemoveFromList(e, list.id)}
                            size="small"
                            color="success"
                          >
                            <CheckCircleIcon fontSize="small" />
                          </IconButton>
                        </Tooltip>
                      )
                    }
                  >
                    <ListItemButton
                      onClick={() => void handleAddToList(list.id)}
                      disabled={alreadyInList}
                    >
                      <ListItemAvatar>
                        {list.first_item?.novel.suggested_source?.cover_min_url ? (
                          <Avatar
                            src={list.first_item.novel.suggested_source.cover_min_url}
                            slotProps={{ img: { width: 200, height: 300, loading: 'lazy', decoding: 'async' } }}
                            alt={list.title}
                            variant="rounded"
                          />
                        ) : (
                          <Avatar sx={{ bgcolor: 'primary.main' }} variant="rounded">
                            <BookIcon />
                          </Avatar>
                        )}
                      </ListItemAvatar>
                      <ListItemText
                        primary={list.title}
                        secondary={t('addToList.novelsCount', { count: list.items_count || 0 })}
                        slotProps={{
                          primary: {
                            style: {
                              fontWeight: alreadyInList ? 'bold' : 'normal',
                            }
                          }
                        }}
                      />
                    </ListItemButton>
                  </ListItem>
                );
              })}
            </List>

            <Box sx={{ mt: 2, textAlign: 'center' }}>
              <Button
                onClick={() => setShowCreateForm(true)}
                startIcon={<AddIcon />}
              >
                {t('addToList.createNewList')}
              </Button>
            </Box>
          </>
        )}
      </DialogContent>

      <DialogActions>
        <Button onClick={handleClose}>{t('common.close')}</Button>
      </DialogActions>
    </Dialog>
  );
};

export default AddToListDialog;
