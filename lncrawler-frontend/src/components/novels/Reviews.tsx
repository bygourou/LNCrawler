import React, { useState, lazy, Suspense } from 'react';
import { useTranslation } from 'react-i18next';
import { keepPreviousData } from '@tanstack/react-query';
import {
  Box,
  Paper,
  Typography,
  Avatar,
  Rating,
  Button,
  Divider,
  Alert,
  CircularProgress,
  Skeleton,
  IconButton,
  Menu,
  MenuItem,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
} from '@mui/material';
import { formatTimeAgo } from '@utils/Misc';
import MoreVertIcon from '@mui/icons-material/MoreVert';
import EditIcon from '@mui/icons-material/Edit';
import DeleteIcon from '@mui/icons-material/Delete';
import { useNovelsReviewsRetrieve } from '../../generated/api/endpoints/novels/novels';
import { useReviewsDestroy } from '../../generated/api/endpoints/reviews/reviews';
import type { ReviewDetail as Review } from '../../generated/api/model/reviewDetail';
import ReviewReactions from '../common/reviews/ReviewReactions';
import UserLink from '@components/profile/UserLink';
import PageNav from '@components/common/PageNav';
import { useAuth } from '@context/AuthContext';
import { Link, useNavigate } from 'react-router-dom';
import ReviewContent from '../common/reviews/ReviewContent';
import { invalidateNovelQueries } from '../../queryClient';

// Lazy so the MDXEditor chunk only loads when the form is opened.
const ReviewForm = lazy(() => import('../common/reviews/ReviewForm'));

// The page size the reviews block has always shown.
const REVIEWS_PAGE_SIZE = 4;

interface ReviewsProps {
  novelSlug: string;
}

const Reviews: React.FC<ReviewsProps> = ({ novelSlug }) => {
  const { t } = useTranslation();
  const { user } = useAuth();
  const navigate = useNavigate();
  // The page is kept with the novel it belongs to, so another novel starts at page 1
  const [pageState, setPageState] = useState({ novelSlug, page: 1 });
  const currentPage = pageState.novelSlug === novelSlug ? pageState.page : 1;
  const reviewsQuery = useNovelsReviewsRetrieve(
    novelSlug,
    { page: currentPage, page_size: REVIEWS_PAGE_SIZE },
    { query: { placeholderData: keepPreviousData } },
  );
  const reviewsPage = reviewsQuery.data?.data;
  const reviews: Review[] = reviewsPage?.results ?? [];
  const totalPages = reviewsPage?.total_pages ?? 1;
  const totalReviews = reviewsPage?.count ?? 0;
  const deleteReview = useReviewsDestroy();
  const [showReviewForm, setShowReviewForm] = useState(false);
  const [editingReview, setEditingReview] = useState<Review | null>(null);
  const [menuAnchor, setMenuAnchor] = useState<null | HTMLElement>(null);
  const [selectedReview, setSelectedReview] = useState<Review | null>(null);
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const error = actionError ?? (reviewsQuery.isError ? t('reviews.loadFailed') : null);

  // The form has saved: the list refetches, so the new or edited review shows in place
  const handleReviewAdded = () => {
    setShowReviewForm(false);
    setEditingReview(null);
  };

  const handleMenuOpen = (event: React.MouseEvent<HTMLElement>, review: Review) => {
    setMenuAnchor(event.currentTarget);
    setSelectedReview(review);
  };

  const handleMenuClose = () => {
    setMenuAnchor(null);
    setSelectedReview(null);
  };

  const handleEditReview = () => {
    setEditingReview(selectedReview);
    setShowReviewForm(true);
    handleMenuClose();
  };

  const handleDeleteReview = async () => {
    if (!selectedReview) return;

    setActionError(null);
    try {
      await deleteReview.mutateAsync({ reviewId: selectedReview.id });
      void invalidateNovelQueries(novelSlug);
      setDeleteDialogOpen(false);
      handleMenuClose();
    } catch (error) {
      console.error('Error deleting review:', error);
      setActionError(t('reviews.deleteFailed'));
    }
  };

  const renderReviewContent = (content: string) => {
    return <ReviewContent content={content} uniqueKey={`review-content-${content.substring(0, 50)}`} />;
  };

  if (reviewsQuery.isPending) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
        <CircularProgress />
      </Box>
    );
  }

  return (
    <Box>
      {error && (
        <Alert severity="error" sx={{ mb: 2 }}>
          {error}
        </Alert>
      )}

      {/* Add Review Section */}
      {!showReviewForm && (user || reviews.length > 0) && (
        <Box sx={{ mb: 3 }}>
          <Button
            variant="contained"
            onClick={() => {
              if (user) {
                setShowReviewForm(true);
              } else {
                void navigate('/login?redirect=' + encodeURIComponent(window.location.pathname));
              }
            }}
            sx={{ borderRadius: 2 }}
          >
            {user ? t('reviews.writeReview') : t('reviews.loginToReview')}
          </Button>
        </Box>
      )}

      {/* Review Form */}
      {showReviewForm && user && (
        <Suspense fallback={<Skeleton variant="rectangular" height={300} sx={{ mb: 3, borderRadius: 2 }} />}>
          <ReviewForm
            novelSlug={novelSlug}
            onReviewAdded={handleReviewAdded}
            onCancel={() => {
              setShowReviewForm(false);
              setEditingReview(null);
            }}
            editingReview={editingReview}
          />
        </Suspense>
      )}

      {/* Reviews Header */}
      <Box sx={{ mb: 3 }}>
        <Typography variant="h6" gutterBottom>
          {t('reviews.heading', { count: totalReviews })}
        </Typography>
      </Box>

      {/* Reviews List */}
      {reviews.length === 0 ? (
        <Paper sx={{ p: 4, textAlign: 'center' }}>
          <Typography variant="body1" sx={{
            color: "text.secondary"
          }}>
            {t('reviews.empty')}
          </Typography>
          {!user && (
            <Button
              variant="contained"
              onClick={() => void navigate('/login?redirect=' + encodeURIComponent(window.location.pathname))}
              sx={{ borderRadius: 2, mt: 2 }}
            >
              {t('reviews.loginToReview')}
            </Button>
          )}
        </Paper>
      ) : (
        <Box>
          {reviews.map((review, index) => (
            <Paper
              key={review.id}
              elevation={1}
              sx={{
                p: 3,
                mb: 2,
                borderRadius: 2,
                border: '1px solid',
                borderColor: 'divider'
              }}
            >
              <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', mb: 2 }}>
                <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
                  <Avatar
                    component={Link}
                    to={`/u/${encodeURIComponent(review.user.username)}`}
                    src={review.user.profile_pic ?? undefined}
                    alt={review.user.username}
                    sx={{ width: 40, height: 40 }}
                  >
                    {review.user.username.charAt(0).toUpperCase()}
                  </Avatar>
                  <Box>
                    <Typography variant="subtitle1" sx={{
                      fontWeight: "bold"
                    }}>
                      <UserLink username={review.user.username} />
                    </Typography>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>
                      {formatTimeAgo(new Date(review.created_at), t)}
                    </Typography>
                  </Box>
                </Box>

                {user && String(user.id) === String(review.user.id) && (
                  <IconButton
                    size="small"
                    onClick={(e) => handleMenuOpen(e, review)}
                  >
                    <MoreVertIcon />
                  </IconButton>
                )}
              </Box>

              <Typography variant="h6" gutterBottom>
                {review.title}
              </Typography>

              <Box sx={{ display: 'flex', alignItems: 'center', mb: 2 }}>
                <Rating value={review.rating} readOnly size="small" />
                <Typography
                  variant="body2"
                  sx={{
                    color: "text.secondary",
                    ml: 1
                  }}>
                  {t('units.stars', { count: review.rating })}
                </Typography>
              </Box>

              {renderReviewContent(review.content)}

              <ReviewReactions
                novelSlug={novelSlug}
                reviewId={review.id}
                reactions={review.reactions}
                currentUserReaction={review.current_user_reaction}
              />

              {index < reviews.length - 1 && <Divider sx={{ mt: 2 }} />}
            </Paper>
          ))}

          {/* Pagination */}
          <PageNav
            page={currentPage}
            totalPages={totalPages}
            onChange={(page) => {
              setActionError(null);
              setPageState({ novelSlug, page });
            }}
            size="large"
            sx={{ mt: 3 }}
          />
        </Box>
      )}

      {/* Review Actions Menu */}
      <Menu
        anchorEl={menuAnchor}
        open={Boolean(menuAnchor)}
        onClose={handleMenuClose}
      >
        <MenuItem onClick={handleEditReview}>
          <EditIcon sx={{ mr: 1 }} fontSize="small" />
          {t('reviews.editReview')}
        </MenuItem>
        <MenuItem onClick={() => setDeleteDialogOpen(true)}>
          <DeleteIcon sx={{ mr: 1 }} fontSize="small" />
          {t('reviews.deleteReview')}
        </MenuItem>
      </Menu>

      {/* Delete Confirmation Dialog */}
      <Dialog open={deleteDialogOpen} onClose={() => setDeleteDialogOpen(false)}>
        <DialogTitle>{t('reviews.deleteTitle')}</DialogTitle>
        <DialogContent>
          <Typography>
            {t('reviews.deleteBody')}
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setDeleteDialogOpen(false)}>{t('common.cancel')}</Button>
          <Button onClick={() => void handleDeleteReview()} color="error" variant="contained">
            {t('common.delete')}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
};

export default Reviews;
