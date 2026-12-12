import type { ReactNode } from 'react';
import { Box, Typography } from '@mui/material';

const DetailRow = ({ label, value }: { label: string; value: ReactNode }) => (
  <Box>
    <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
      {label}
    </Typography>
    {typeof value === 'string' ? (
      <Typography variant="body1">{value}</Typography>
    ) : (
      <Typography variant="body1" component="div">{value}</Typography>
    )}
  </Box>
);

export default DetailRow;
