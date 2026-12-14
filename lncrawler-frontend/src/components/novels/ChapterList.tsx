import { Component, useMemo, type ReactNode } from 'react';
import { useUrlListState, useUrlSearch } from '@utils/useUrlListState';
import { useParams, useLocation, Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useSuspenseQuery } from '@tanstack/react-query';
import {
  Container,
  Typography,
  List,
  ListItem,
  ListItemButton,
  ListItemText,
  Paper,
  Box,
  Button,
  Divider,
  TextField,
  InputAdornment,
  FormControl,
  InputLabel,
  Select,
  MenuItem,
  Stack,
  SelectChangeEvent,
  Grid as Grid,
  Alert,
} from '@mui/material';
import ArrowBackIcon from '@mui/icons-material/ArrowBack';
import SearchIcon from '@mui/icons-material/Search';
import { Chapter } from '@models/novels_types';
import BreadcrumbNav from '../common/BreadcrumbNav';
import PageNav from '@components/common/PageNav';
import BookIcon from '@mui/icons-material/Book';
import LanguageIcon from '@mui/icons-material/Language';
import ListAltIcon from '@mui/icons-material/ListAlt';
import { getVolumeHeading } from '@utils/Misc';
import { reportError } from '@services/errorReporter';
import SeoMeta, { DEFAULT_OG_IMAGE } from '../common/SeoMeta';
import { CHAPTER_PAGE_SIZE, chapterPageOptions } from '../reader/panels/chapterList';
import { chapterListRequestFromUrl } from './chapterListRequest';

// A failed chapter page shows the list's own message in place of the page. A new `resetKey` (the URL's
// query string) clears it, so the next page is tried; the page itself stays mounted while the search is typed.
interface ErrorBoundaryProps {
  resetKey: string;
  fallback: ReactNode;
  children: ReactNode;
}

class ChapterListErrorBoundary extends Component<ErrorBoundaryProps, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: unknown) {
    reportError(error, { context: 'chapter list query' });
  }

  componentDidUpdate(previous: ErrorBoundaryProps) {
    if (this.state.failed && previous.resetKey !== this.props.resetKey) this.setState({ failed: false });
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

const ChapterListFailed = () => {
  const { t } = useTranslation();
  return (
    <Container>
      <Button startIcon={<ArrowBackIcon />} component={Link} to={`/`} sx={{ mt: 2 }}>
        {t('chapterList.backToNovels')}
      </Button>
      <Paper elevation={3} sx={{ p: 3, textAlign: 'center', mt: 3 }}>
        <Typography color="error">{t('chapterList.loadFailed')}</Typography>
      </Paper>
    </Container>
  );
};

const ChapterListContent = ({ novelSlug, sourceSlug }: { novelSlug: string; sourceSlug: string }) => {
  const { t } = useTranslation();
  const { searchParams, setParams } = useUrlListState();
  const request = chapterListRequestFromUrl(searchParams, novelSlug, sourceSlug);
  // The loader prefetched this query: the page suspends only while that request is still running.
  const { data: chapterData } = useSuspenseQuery(chapterPageOptions(request));
  const { page = 1, pageSize = CHAPTER_PAGE_SIZE } = request;

  // The debounced search is mirrored into the URL, which the query reads.
  const [searchTerm, setSearchTerm] = useUrlSearch('q');

  // Organize chapters by volume
  const { volumeChapters, volumes } = useMemo(() => {
    const chaptersByVolume: { [key: number]: Chapter[] } = {};
    const volumeList: Set<number> = new Set();

    chapterData.results.forEach((chapter: Chapter) => {
      const volume = chapter.volume || 0;
      volumeList.add(volume);
      if (!chaptersByVolume[volume]) {
        chaptersByVolume[volume] = [];
      }
      chaptersByVolume[volume].push(chapter);
    });

    return { volumeChapters: chaptersByVolume, volumes: Array.from(volumeList).sort((a, b) => a - b) };
  }, [chapterData]);

  const handlePageChange = (value: number) => {
    setParams({ page: String(value) });
  };

  const handlePageSizeChange = (event: SelectChangeEvent<number>) => {
    setParams({ page_size: String(Number(event.target.value)), page: null });
  };

  const pageUrl = window.location.href;

  const metaTitle = t('chapterList.metaTitle', { novel: chapterData.novel_title, source: chapterData.source_name });
  const metaDescription = t('chapterList.metaDescription', { count: chapterData.count, novel: chapterData.novel_title, source: chapterData.source_name });
  const metaKeywords = t('chapterList.keywords', { novel: chapterData.novel_title, source: chapterData.source_name });
  const ogImage = chapterData.source_overview_image_url || DEFAULT_OG_IMAGE;

  return (
    <Container maxWidth="md">
      <SeoMeta
        title={metaTitle}
        description={metaDescription.substring(0, 160)}
        keywords={metaKeywords}
        image={ogImage}
        canonical={pageUrl}
      />

      <BreadcrumbNav
        items={[
          {
            label: chapterData.novel_title,
            icon: <BookIcon fontSize="inherit" />
          },
          {
            label: chapterData.source_name,
            link: `/novels/${novelSlug}/${sourceSlug}`,
            icon: <LanguageIcon fontSize="inherit" />
          },
          {
            label: t('chapterList.chapters'),
            icon: <ListAltIcon fontSize="inherit" />
          }
        ]}
      />

      <Button component={Link} to={`/novels/${novelSlug}/${sourceSlug}`} startIcon={<ArrowBackIcon />} sx={{ mt: 2 }}>
        {t('chapterList.backToSource')}
      </Button>

      {chapterData.is_dmca && (
        <Alert severity="error" sx={{ mt: 2 }}>
          {t('chapterList.dmcaNotice')}
        </Alert>
      )}

      <Paper elevation={3} sx={{ p: 3, mt: 2 }}>
        <Typography variant="h4" gutterBottom>
          {chapterData.novel_title}
        </Typography>

        <Typography variant="subtitle1" gutterBottom sx={{
          color: "text.secondary"
        }}>
          {t('chapterList.sourcePrefix')} {chapterData.source_name}
        </Typography>

        <Box sx={{ mt: 3, mb: 2 }}>
          <TextField
            fullWidth
            placeholder={t('chapterList.searchPlaceholder')}
            variant="outlined"
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            slotProps={{
              input: {
                startAdornment: (
                  <InputAdornment position="start">
                    <SearchIcon />
                  </InputAdornment>
                ),
              }
            }}
          />
        </Box>

        <Box sx={{ mt: 3, mb: 3 }}>
          <Grid container spacing={2} sx={{
            alignItems: "center"
          }}>
            <Grid>
              <Typography variant="subtitle1">
                {t('chapterList.totalChapters', { count: chapterData.count })}
              </Typography>
            </Grid>
            <Grid size="grow">
              <Stack
                direction="row"
                spacing={2}
                sx={{
                  alignItems: "center",
                  justifyContent: "flex-end"
                }}>
                <Typography variant="body2">
                  {t('chapterList.pageOf', { current: page, total: chapterData.total_pages })}
                </Typography>
                <FormControl variant="outlined" size="small" sx={{ minWidth: 120 }}>
                  <InputLabel id="page-size-label">{t('chapterList.perPage')}</InputLabel>
                  <Select
                    labelId="page-size-label"
                    value={pageSize}
                    onChange={handlePageSizeChange}
                    label={t('chapterList.perPage')}
                  >
                    <MenuItem value={50}>50</MenuItem>
                    <MenuItem value={100}>100</MenuItem>
                    <MenuItem value={200}>200</MenuItem>
                    <MenuItem value={500}>500</MenuItem>
                  </Select>
                </FormControl>
              </Stack>
            </Grid>
          </Grid>
        </Box>

        <PageNav
          page={page}
          totalPages={chapterData.total_pages}
          onChange={handlePageChange}
          showEdgeButtons
          sx={{ mb: 3 }}
        />

        {volumes.length > 0 ? (
          volumes.map(volume => {
            if (!volumeChapters[volume] || volumeChapters[volume].length === 0) return null;

            const volumeTitle = getVolumeHeading(t, volume, volumeChapters[volume][0].volume_title);
            const showHeader = volumeTitle !== '';

            return (
              <Box key={volume} sx={{ mb: 4 }}>
                {showHeader && (
                  <>
                    <Typography variant="h6" sx={{ mt: 2, mb: 1 }}>
                      {volumeTitle}
                    </Typography>
                    <Divider sx={{ mb: 2 }} />
                  </>
                )}

                <List disablePadding>
                  {volumeChapters[volume].map((chapter) => (
                    <ListItem disablePadding key={chapter.id} divider>
                      <ListItemButton
                        component={Link}
                        to={`/novels/${novelSlug}/${sourceSlug}/chapter/${chapter.chapter_id}`}
                        disabled={!chapter.has_content}
                        sx={{
                          opacity: chapter.has_content && !chapterData.is_dmca ? 1 : 0.5,
                          '&.Mui-disabled': {
                            opacity: 0.5,
                          }
                        }}
                      >
                        <ListItemText
                          primary={chapter.display_title}
                          secondary={!chapter.has_content ? t('chapterList.contentUnavailable') : null}
                        />
                      </ListItemButton>
                    </ListItem>
                  ))}
                </List>
              </Box>
            );
          })
        ) : (
          <Typography variant="body1" sx={{ textAlign: 'center', py: 4 }}>
            {t('chapterList.noChapters')}
          </Typography>
        )}

        <PageNav
          page={page}
          totalPages={chapterData.total_pages}
          onChange={handlePageChange}
          showEdgeButtons
          sx={{ mt: 3 }}
        />
      </Paper>
    </Container>
  );
};

const ChapterList = () => {
  const { novelSlug, sourceSlug } = useParams<{ novelSlug: string; sourceSlug: string }>();
  const { search } = useLocation();
  if (!novelSlug || !sourceSlug) return <ChapterListFailed />;
  return (
    <ChapterListErrorBoundary resetKey={search} fallback={<ChapterListFailed />}>
      <ChapterListContent novelSlug={novelSlug} sourceSlug={sourceSlug} />
    </ChapterListErrorBoundary>
  );
};

export default ChapterList;
