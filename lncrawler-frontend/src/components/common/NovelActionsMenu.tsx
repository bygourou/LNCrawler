import React, { useState } from 'react';
import { Box, IconButton, ListItemIcon, ListItemText, Menu, MenuItem } from '@mui/material';
import type { SxProps } from '@mui/material';
import MoreVertIcon from '@mui/icons-material/MoreVert';
import BookmarkIcon from '@mui/icons-material/Bookmark';
import BookmarkBorderIcon from '@mui/icons-material/BookmarkBorder';
import PlaylistAddIcon from '@mui/icons-material/PlaylistAdd';
import { useUsersBookmarksNovelsAddCreate, useUsersBookmarksNovelsRemoveDestroy } from '../../generated/api/endpoints/users/users';
import { useAuth } from '@context/AuthContext';
import { useTranslation } from 'react-i18next';
import AddToListDialog from '@components/readinglist/AddToListDialog';
import { invalidateBookmarkQueries } from './bookmarkQueries';

interface NovelActionsMenuProps {
  novelId: string;
  displayTitle: string;
  slug: string;
  isBookmarked?: boolean | null;
  customSx?: SxProps;
  buttonSize?: number;
  variant?: 'cover' | 'body';
}

/**
 * Burger menu exposing bookmark and add-to-reading-list actions on novel cards
 * that don't render those actions directly. Only visible to logged-in users.
 */
const NovelActionsMenu: React.FC<NovelActionsMenuProps> = ({
  novelId,
  displayTitle,
  slug,
  isBookmarked = false,
  customSx = {},
  buttonSize = 36,
  variant = 'body',
}) => {
  const { isAuthenticated } = useAuth();
  const { t } = useTranslation();
  const [anchorEl, setAnchorEl] = useState<null | HTMLElement>(null);
  // The label follows the last confirmed toggle, so it does not flip back while the lists refetch.
  const [bookmarked, setBookmarked] = useState<boolean>(!!isBookmarked);
  const [listOpen, setListOpen] = useState(false);
  const onSuccess = (value: boolean) => {
    setBookmarked(value);
    invalidateBookmarkQueries(slug);
  };
  const addBookmark = useUsersBookmarksNovelsAddCreate({
    mutation: {
      onSuccess: () => onSuccess(true),
      onError: (error) => console.error('Error toggling bookmark:', error),
    },
  });
  const removeBookmark = useUsersBookmarksNovelsRemoveDestroy({
    mutation: {
      onSuccess: () => onSuccess(false),
      onError: (error) => console.error('Error toggling bookmark:', error),
    },
  });
  const bookmarkLoading = addBookmark.isPending || removeBookmark.isPending;

  if (!isAuthenticated) return null;

  const closeMenu = () => setAnchorEl(null);

  const handleToggleBookmark = () => {
    closeMenu();
    if (bookmarkLoading) return;
    if (bookmarked) {
      removeBookmark.mutate({ novelSlug: slug });
    } else {
      addBookmark.mutate({ novelSlug: slug });
    }
  };

  const handleAddToList = () => {
    closeMenu();
    setListOpen(true);
  };

  return (
    <>
      <Box sx={customSx}>
        <IconButton
          size="small"
          aria-label={t('novelActions.menu')}
          onClick={(e) => {
            e.stopPropagation();
            e.preventDefault();
            setAnchorEl(e.currentTarget);
          }}
          sx={{
            color: variant === 'cover' ? 'white' : 'primary.main',
            bgcolor: variant === 'cover' ? 'rgba(0, 0, 0, 0.6)' : 'transparent',
            '&:hover': {
              bgcolor: variant === 'cover' ? 'rgba(0, 0, 0, 0.8)' : 'transparent',
              color: variant === 'cover' ? 'white' : 'primary.light',
            },
            width: buttonSize,
            height: buttonSize,
          }}
        >
          <MoreVertIcon fontSize="small" />
        </IconButton>
      </Box>

      <Menu
        anchorEl={anchorEl}
        open={Boolean(anchorEl)}
        onClose={closeMenu}
      >
        <MenuItem onClick={handleToggleBookmark} disabled={bookmarkLoading}>
          <ListItemIcon>
            {bookmarked ? <BookmarkIcon fontSize="small" /> : <BookmarkBorderIcon fontSize="small" />}
          </ListItemIcon>
          <ListItemText>{bookmarked ? t('novelActions.removeBookmark') : t('novelActions.bookmark')}</ListItemText>
        </MenuItem>
        <MenuItem onClick={handleAddToList}>
          <ListItemIcon><PlaylistAddIcon fontSize="small" /></ListItemIcon>
          <ListItemText>{t('novelActions.addToReadingList')}</ListItemText>
        </MenuItem>
      </Menu>

      <AddToListDialog
        open={listOpen}
        onClose={() => setListOpen(false)}
        novelId={novelId}
        displayTitle={displayTitle}
      />
    </>
  );
};

export default NovelActionsMenu;
