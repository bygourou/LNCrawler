import React, { useState } from 'react';
import { Box, IconButton } from '@mui/material';
import type { SxProps } from '@mui/material';
import BookmarkIcon from '@mui/icons-material/Bookmark';
import BookmarkBorderIcon from '@mui/icons-material/BookmarkBorder';
import { useUsersBookmarksNovelsAddCreate, useUsersBookmarksNovelsRemoveDestroy } from '../../generated/api/endpoints/users/users';
import { useAuth } from '@context/AuthContext';
import { invalidateBookmarkQueries } from './bookmarkQueries';

interface BookmarkButtonProps {
  isBookmarked: boolean;
  slug: string;
  customSx?: SxProps;
}

const BookmarkButton: React.FC<BookmarkButtonProps> = ({
  isBookmarked: initialIsBookmarked,
  slug,
  customSx = {}
}) => {
  const { isAuthenticated } = useAuth();
  // The icon follows the last confirmed toggle, so it does not flip back while the lists refetch.
  const [isBookmarked, setIsBookmarked] = useState<boolean>(initialIsBookmarked);
  const onSuccess = (bookmarked: boolean) => {
    setIsBookmarked(bookmarked);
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

  const handleBookmarkClick = (e: React.MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();

    if (!isAuthenticated || bookmarkLoading) return;

    if (isBookmarked) {
      removeBookmark.mutate({ novelSlug: slug });
    } else {
      addBookmark.mutate({ novelSlug: slug });
    }
  };

  if (!isAuthenticated) return null;

  return (
    <Box sx={customSx}>
      <IconButton
        size="small"
        onClick={handleBookmarkClick}
        sx={{
          bgcolor: 'rgba(0, 0, 0, 0.6)',
          color: 'white',
          '&:hover': {
            bgcolor: 'rgba(0, 0, 0, 0.8)',
          },
          width: 36,
          height: 36,
        }}
      >
        {isBookmarked ? <BookmarkIcon /> : <BookmarkBorderIcon />}
      </IconButton>
    </Box>
  );
};

export default BookmarkButton;
