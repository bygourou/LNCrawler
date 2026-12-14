import React, { useState } from 'react';
import { Box, IconButton, Tooltip } from '@mui/material';
import type { SxProps } from '@mui/material';
import DoneAllIcon from '@mui/icons-material/DoneAll';
import { useUsersReadingHistoryPositionChapterCreate } from '../../generated/api/endpoints/users/users';
import { queryClient } from '../../queryClient';
import { useAuth } from '@context/AuthContext';
import type { NovelTitleSources } from '@utils/Misc';
import { useTranslation } from 'react-i18next';
import MarkAsReadConfirmDialog from './MarkAsReadConfirmDialog';
import { invalidateBookmarkQueries } from './bookmarkQueries';
import { getMarkAsReadTarget, hasUnreadChapters } from './markAsRead';
import type { MarkableNovel, MarkAsReadTarget } from './markAsRead';

interface MarkAsReadButtonProps {
  // The confirm dialog names the novel, so it needs its source titles too.
  novel: MarkableNovel & NovelTitleSources;
  onMarkAsRead?: () => void;
  customSx?: SxProps;
  // The place to mark, given by the page instead of the novel's reading row (null: nothing to mark).
  // With it the button shows while there is a target, whether or not the row has unread chapters.
  target?: MarkAsReadTarget | null;
}

const MarkAsReadButton: React.FC<MarkAsReadButtonProps> = ({
  novel,
  onMarkAsRead,
  customSx = {},
  target: givenTarget,
}) => {
  const { isAuthenticated } = useAuth();
  const { t } = useTranslation();
  const [showConfirmation, setShowConfirmation] = useState(false);
  const markAsRead = useUsersReadingHistoryPositionChapterCreate({
    mutation: {
      onSuccess: () => {
        // The reading position feeds the novel pages, the lists and the reading history.
        invalidateBookmarkQueries(novel.slug);
        void queryClient.invalidateQueries({ queryKey: ['/users/reading-history/'] });
        onMarkAsRead?.();
      },
      onError: (error) => console.error('Error marking novel as read:', error),
    },
  });
  const isLoading = markAsRead.isPending;

  const hasGivenTarget = givenTarget !== undefined;
  const target = hasGivenTarget ? givenTarget : getMarkAsReadTarget(novel);
  const canMarkAll = hasGivenTarget ? target !== null : hasUnreadChapters(novel);

  const handleMarkAsReadClick = (e: React.MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();

    if (!isAuthenticated || isLoading || !canMarkAll) return;

    setShowConfirmation(true);
  };

  const handleConfirmMarkAsRead = () => {
    setShowConfirmation(false);
    if (!target) return;
    // Marking all as read moves the position to the latest chapter
    markAsRead.mutate({
      novelSlug: novel.slug,
      sourceSlug: target.sourceSlug,
      chapterNumber: target.chapterNumber,
      data: { progress: 1 },
    });
  };

  const handleCancelConfirmation = () => {
    setShowConfirmation(false);
  };

  if (!isAuthenticated || !canMarkAll) return null;

  return (
    <>
      <Box sx={customSx}>
        <Tooltip title={t('markAsRead.tooltip')} arrow>
          <IconButton
            size="small"
            onClick={(e) => void handleMarkAsReadClick(e)}
            disabled={isLoading}
            sx={{
              bgcolor: 'rgba(0, 0, 0, 0.6)',
              color: 'white',
              '&:hover': {
                bgcolor: 'rgba(0, 0, 0, 0.8)',
              },
              '&:disabled': {
                bgcolor: 'rgba(0, 0, 0, 0.4)',
                color: 'rgba(255, 255, 255, 0.5)',
              },
              width: 36,
              height: 36,
            }}
          >
            <DoneAllIcon />
          </IconButton>
        </Tooltip>
      </Box>

      <MarkAsReadConfirmDialog
        open={showConfirmation}
        novel={novel}
        loading={isLoading}
        onConfirm={handleConfirmMarkAsRead}
        onClose={handleCancelConfirmation}
      />
    </>
  );
};

export default MarkAsReadButton;
