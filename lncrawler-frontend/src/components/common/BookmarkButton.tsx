import React, { useState } from 'react';
import { Box, IconButton } from '@mui/material';
import type { SxProps } from '@mui/material';
import BookmarkIcon from '@mui/icons-material/Bookmark';
import BookmarkBorderIcon from '@mui/icons-material/BookmarkBorder';
import { usersBookmarksNovelsAddCreate, usersBookmarksNovelsRemoveDestroy } from '../../generated/api/endpoints/users/users';
import { useAuth } from '@context/AuthContext';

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
  const [isBookmarked, setIsBookmarked] = useState<boolean>(initialIsBookmarked);
  const [bookmarkLoading, setBookmarkLoading] = useState(false);

  const handleBookmarkClick = async (e: React.MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();

    if (!isAuthenticated || bookmarkLoading) return;

    try {
      setBookmarkLoading(true);

      if (isBookmarked) {
        await usersBookmarksNovelsRemoveDestroy(slug);
        setIsBookmarked(false);
      } else {
        await usersBookmarksNovelsAddCreate(slug);
        setIsBookmarked(true);
      }
    } catch (error) {
      console.error('Error toggling bookmark:', error);
    } finally {
      setBookmarkLoading(false);
    }
  };

  if (!isAuthenticated) return null;

  return (
    <Box sx={customSx}>
      <IconButton
        size="small"
        onClick={(e) => void handleBookmarkClick(e)}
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
