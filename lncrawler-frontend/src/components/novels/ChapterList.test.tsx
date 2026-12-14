import { Suspense } from 'react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import type { NovelChaptersResponse } from '@models/novels_types';
import { novelService } from '@services/novel.service';
import i18n, { i18nReady } from '../../i18n';
import { createTestQueryClient } from '../../test/queryWrapper';
import { chapterPageOptions } from '../reader/panels/chapterList';
import ChapterList from './ChapterList';
import { chapterListRequestFromUrl } from './chapterListRequest';

vi.mock('@services/novel.service', () => ({
  novelService: { getNovelChapters: vi.fn() },
}));

vi.mock('@services/errorReporter', () => ({ reportError: vi.fn() }));

const getChapters = vi.mocked(novelService.getNovelChapters);

beforeAll(async () => {
  await i18nReady;
  await i18n.changeLanguage('en');
});

beforeEach(() => {
  getChapters.mockReset();
});

// RTL's automatic cleanup only runs with vitest globals, which this repo does not enable
afterEach(cleanup);

const page: NovelChaptersResponse = {
  results: [
    { id: 1, chapter_id: 11, number: 1, title: '', display_title: 'Chapter 1 Arrival', url: '', volume: 0, volume_title: null, has_content: true },
  ],
  count: 1,
  total_pages: 1,
  page: 1,
  next: null,
  previous: null,
  novel_id: 'novel-1',
  novel_title: 'Rising',
  novel_slug: 'rising',
  source_id: 'source-1',
  source_name: 'site',
  source_slug: 'site',
  source_overview_image_url: null,
  is_dmca: false,
  has_volumes: false,
};

const renderPage = (client: QueryClient) =>
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/novels/rising/site/chapterlist']}>
        <Routes>
          <Route
            path="/novels/:novelSlug/:sourceSlug/chapterlist"
            element={<Suspense fallback={<p>loading</p>}><ChapterList /></Suspense>}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );

// The URL of the page maps to the request the loader prefetches and the page reads
describe('chapterListRequestFromUrl', () => {
  it('uses the first page of 100 rows with no search by default', () => {
    expect(chapterListRequestFromUrl(new URLSearchParams(), 'rising', 'site')).toEqual({
      novelSlug: 'rising', sourceSlug: 'site', page: 1, pageSize: 100, search: '',
    });
  });

  it('reads the page, the size and the search from the URL', () => {
    expect(chapterListRequestFromUrl(new URLSearchParams('page=3&page_size=50&q=dragon'), 'rising', 'site')).toEqual({
      novelSlug: 'rising', sourceSlug: 'site', page: 3, pageSize: 50, search: 'dragon',
    });
  });
});

describe('ChapterList', () => {
  it('renders the page the loader prefetched, with one request in total', async () => {
    getChapters.mockResolvedValue(page);
    const client = createTestQueryClient();
    await client.prefetchQuery(chapterPageOptions(chapterListRequestFromUrl(new URLSearchParams(), 'rising', 'site')));

    renderPage(client);

    expect(await screen.findByText('Chapter 1 Arrival')).toBeTruthy();
    expect(getChapters).toHaveBeenCalledTimes(1);
  });

  it('shows the list message in place of the page when the chapters fail to load', async () => {
    getChapters.mockRejectedValue(new Error('network down'));

    renderPage(createTestQueryClient());

    expect(await screen.findByText('Failed to load chapters. Please try again later.')).toBeTruthy();
  });
});
