import { describe, expect, it } from 'vitest';
import type { CardSource, LibrarySource, NovelDetail, NovelFromSource } from '@models/novels_types';
import { isFullSource, sourceCoverUrl } from './sourceView';

// What a library card sends: the preview columns only.
const preview: LibrarySource = {
  title: 'Preview',
  source_slug: 'src',
  novel_slug: 'novel',
  novel_id: 'novel-1',
  cover_min_url: 'https://example.com/thumb.jpg',
  available_chapters_count: 3,
  latest_available_chapter: null,
  is_adult: false,
};

// What a home card sends in router state: the card profile, which has authors but no detail fields.
const card: CardSource = {
  id: 1,
  ...preview,
  authors: ['Author'],
  tags: ['Fantasy'],
  edition: null,
  chapters_count: 3,
};

// The novel the source page nests in its detail payload.
const novel: NovelDetail = {
  id: 'novel-1',
  slug: 'novel',
  sources: [],
  avg_rating: null,
  rating_count: 0,
  user_rating: null,
  total_views: 0,
  weekly_views: 0,
  suggested_source: null,
  is_adult: false,
  is_bookmarked: null,
  reading_history: null,
  reading_source: null,
  similar_novels: [],
  reading_lists: [],
};

// A full source, as the detail fetch carries it (no cover_min_url: the detail profile omits it).
const full: NovelFromSource = {
  id: 1,
  title: 'Preview',
  source_url: 'https://example.com/novel',
  source_name: 'Example',
  source_slug: 'src',
  edition: null,
  authors: ['Author'],
  tags: ['Fantasy'],
  genres: [],
  synopsis: null,
  has_crawler: true,
  cover_url: 'https://example.com/cover.jpg',
  language: 'en',
  status: 'Ongoing',
  chapters_count: 3,
  available_chapters_count: 3,
  last_chapter_update: '2026-01-01T00:00:00Z',
  upvotes: 0,
  downvotes: 0,
  vote_score: 0,
  user_vote: null,
  novel_id: 'novel-1',
  novel_slug: 'novel',
  novel_title: 'Novel',
  overview_url: null,
  latest_available_chapter: null,
  first_available_chapter: null,
  novelupdates_url: null,
  volumes: null,
  reading_history: null,
  editors: [],
  translators: [],
  alternative_titles: [],
  original_publisher: null,
  english_publisher: null,
  is_adult: false,
  adult_tags: [],
  novel,
};

describe('isFullSource', () => {
  it('treats a library preview as a preview', () => {
    expect(isFullSource(preview)).toBe(false);
  });

  it('treats a home card source as a preview, even though it carries authors', () => {
    expect(isFullSource(card)).toBe(false);
  });

  it('treats the detail fetch as full', () => {
    expect(isFullSource(full)).toBe(true);
  });

  it('is false without a source', () => {
    expect(isFullSource(null)).toBe(false);
    expect(isFullSource(undefined)).toBe(false);
  });
});

describe('sourceCoverUrl', () => {
  it('uses the detail cover for a full source', () => {
    expect(sourceCoverUrl(full)).toBe('https://example.com/cover.jpg');
  });

  it('uses the thumbnail for a preview or a card', () => {
    expect(sourceCoverUrl(preview)).toBe('https://example.com/thumb.jpg');
    expect(sourceCoverUrl(card)).toBe('https://example.com/thumb.jpg');
  });
});
