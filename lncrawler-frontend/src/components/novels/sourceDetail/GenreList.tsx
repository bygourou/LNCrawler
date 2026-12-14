import { Box, Chip, alpha, useTheme } from '@mui/material';
import { Link } from 'react-router-dom';

interface GenreListProps {
  genres: readonly string[];
}

// The source's genres (the vote-flagged tags the detail profile splits out),
// rendered like NovelTags but linking to the genre search filter.
const GenreList: React.FC<GenreListProps> = ({ genres }) => {
  const theme = useTheme();

  return (
    <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1, alignItems: 'center' }}>
      {genres.map((genre) => (
        <Link
          to={`/novels/search?genre=${encodeURIComponent(genre)}`}
          key={genre}
          style={{ textDecoration: 'none' }}
        >
          <Chip
            label={genre}
            size="small"
            variant="outlined"
            clickable
            sx={{
              borderColor: alpha(theme.palette.secondary.main, 0.5),
              color: theme.palette.text.primary,
              '&:hover': {
                bgcolor: alpha(theme.palette.secondary.main, 0.1),
              },
            }}
          />
        </Link>
      ))}
    </Box>
  );
};

export default GenreList;
