import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import i18n, { i18nReady } from '../../../i18n';
import type { ChapterStream } from '../hooks/useChapterStream';
import ChapterStreamEnd from './ChapterStreamEnd';

// The component reads its sentences from the app's own catalog (ICU syntax, so the real instance)
beforeAll(async () => {
  await i18nReady;
  await i18n.changeLanguage('en');
});

// RTL's automatic cleanup only runs with vitest globals, which this repo does not enable
afterEach(cleanup);

const stream = (overrides: Partial<ChapterStream>): ChapterStream => ({
  chapters: [],
  loading: false,
  end: null,
  endChapter: null,
  endChapterNumber: null,
  loadMore: async () => {},
  retry: async () => {},
  trimTop: () => false,
  bumpCommentCount: () => {},
  ...overrides,
});

const renderEnd = (overrides: Partial<ChapterStream>) =>
  render(
    <MemoryRouter>
      <ChapterStreamEnd stream={stream(overrides)} novelSlug="novel" sourceSlug="source" />
    </MemoryRouter>,
  );

// The block names the chapter the stream stopped at by its number, and links to its position
describe('ChapterStreamEnd', () => {
  it('names the unavailable chapter by the number the API sent', () => {
    renderEnd({ end: 'unavailable', endChapter: 6, endChapterNumber: 5.5 });
    expect(screen.getByRole('status').textContent).toBe('Chapter 5.5 is unavailable.');
    expect(screen.getByRole('link').textContent).toBe('Open chapter 5.5');
    expect(screen.getByRole('link').getAttribute('href')).toBe('/novels/novel/source/chapter/6');
  });

  it('links to the position while naming the number, when they differ', () => {
    renderEnd({ end: 'gap', endChapter: 3, endChapterNumber: 2 });
    expect(screen.getByRole('status').textContent).toBe('Chapter 2 is unavailable.');
    expect(screen.getByRole('link').getAttribute('href')).toBe('/novels/novel/source/chapter/3');
  });

  it('falls back to the position when the API sent no number', () => {
    renderEnd({ end: 'gap', endChapter: 6, endChapterNumber: null });
    expect(screen.getByRole('status').textContent).toBe('Chapter 6 is unavailable.');
    expect(screen.getByRole('link').textContent).toBe('Open chapter 6');
  });

  it('shows the end of the novel without a chapter', () => {
    renderEnd({ end: 'last' });
    expect(screen.getByRole('status').textContent).toBe("You've reached the latest chapter.");
    expect(screen.queryByRole('link')).toBeNull();
  });
});
