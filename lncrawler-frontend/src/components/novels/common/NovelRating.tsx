import { useState } from 'react';
import { Rating, Typography, Box, alpha, useTheme } from '@mui/material';
import StarIcon from '@mui/icons-material/Star';
import StarBorderIcon from '@mui/icons-material/StarBorder';
import { useNovelsRateCreate } from '../../../generated/api/endpoints/novels/novels';
import { invalidateNovelQueries } from '../../../queryClient';

interface NovelRatingProps {
  novelSlug: string;
  initialUserRating: number | null;
  initialAvgRating: number | null;
  initialRatingCount: number;
  disabled?: boolean;
  size?: 'small' | 'medium' | 'large';
}

const NovelRating: React.FC<NovelRatingProps> = ({
  novelSlug,
  initialUserRating,
  initialAvgRating,
  initialRatingCount,
  disabled = false,
  size = 'small',
}) => {
  const theme = useTheme();
  const [userRating, setUserRating] = useState<number | null>(initialUserRating);
  const [avgRating, setAvgRating] = useState<number | null>(initialAvgRating);
  const [ratingCount, setRatingCount] = useState<number>(initialRatingCount);
  // A new rating changes the novel's counts on every cached page of it.
  const rate = useNovelsRateCreate({
    mutation: { onSuccess: (_data, { novelSlug: slug }) => void invalidateNovelQueries(slug) },
  });
  const ratingInProgress = rate.isPending;

  const handleRatingChange = async (_event: React.SyntheticEvent, value: number | null) => {
    if (!value || !novelSlug || ratingInProgress) return;

    try {
      const { data: ratingResponse } = await rate.mutateAsync({ novelSlug, data: { rating: value } });
      setUserRating(ratingResponse.user_rating);
      setAvgRating(ratingResponse.avg_rating);
      setRatingCount(ratingResponse.rating_count);
    } catch (err) {
      console.error('Error rating novel:', err);
      // Optionally, revert to previous state or show an error message
    }
  };

  return (
    <Box
      sx={{
        display: 'inline-flex',
        alignItems: 'center',
        bgcolor: alpha('#f39c12', 0.3),
        backdropFilter: 'blur(10px)',
        px: 2,
        py: 0.75,
        borderRadius: 6,
        border: `1px solid ${alpha('#f39c12', 0.5)}`,
      }}
    >
      <Rating
        name={`novel-rating-${novelSlug}`}
        value={userRating || 0}
        onChange={(_event, value) => void handleRatingChange(_event, value)}
        precision={1}
        icon={<StarIcon fontSize={size} sx={{ color: '#f39c12' }} />}
        emptyIcon={<StarBorderIcon fontSize={size} sx={{ color: alpha('#f39c12', 0.6) }} />}
        disabled={disabled || ratingInProgress}
        size={size}
      />

      <Typography
        variant="body2"
        sx={{ ml: 1, color: theme.palette.common.white, fontWeight: 600 }}
      >
        {avgRating ? `${avgRating.toFixed(1)}` : 'No ratings'}
        {ratingCount > 0 ?
          <Box component="span" sx={{ ml: 0.5, color: alpha(theme.palette.common.white, 0.7) }}>
            ({ratingCount} {ratingCount === 1 ? 'rating' : 'ratings'})
          </Box> : ''}
      </Typography>
    </Box>
  );
};

export default NovelRating;
