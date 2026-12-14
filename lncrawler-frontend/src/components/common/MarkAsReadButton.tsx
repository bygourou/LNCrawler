import React, { useState } from 'react';
import { Box, IconButton, Tooltip } from '@mui/material';
import type { SxProps } from '@mui/material';
import DoneAllIcon from '@mui/icons-material/DoneAll';
import { userService } from '@services/user.service';
import { useAuth } from '@context/AuthContext';
import type { NovelTitleSources } from '@utils/Misc';
import { useTranslation } from 'react-i18next';
import MarkAsReadConfirmDialog from './MarkAsReadConfirmDialog';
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
  const [isLoading, setIsLoading] = useState(false);
  const [showConfirmation, setShowConfirmation] = useState(false);

  const hasGivenTarget = givenTarget !== undefined;
  const target = hasGivenTarget ? givenTarget : getMarkAsReadTarget(novel);
  const canMarkAll = hasGivenTarget ? target !== null : hasUnreadChapters(novel);

  const handleMarkAsReadClick = (e: React.MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();

    if (!isAuthenticated || isLoading || !canMarkAll) return;

    setShowConfirmation(true);
  };

  const handleConfirmMarkAsRead = async () => {
    try {
      setIsLoading(true);
      setShowConfirmation(false);

      if (target) {
        // Marking all as read moves the position to the latest chapter
        await userService.saveReadingPosition(novel.slug, target.sourceSlug, target.chapterNumber, 1);
        onMarkAsRead?.();
      }
    } catch (error) {
      console.error('Error marking novel as read:', error);
    } finally {
      setIsLoading(false);
    }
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
        onConfirm={() => void handleConfirmMarkAsRead()}
        onClose={handleCancelConfirmation}
      />
    </>
  );
};

export default MarkAsReadButton;
