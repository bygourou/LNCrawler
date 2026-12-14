import { describe, expect, it } from 'vitest';
import type { NovelChaptersResponse } from '@models/novels_types';
import { chapterIndex, pageRange } from './chapterList';

// A page of the unfiltered list with the given chapter numbers; `page` is its number
const page = (pageNumber: number, chapterIds: number[]): NovelChaptersResponse => ({
  results: chapterIds.map((chapter_id) => ({ id: chapter_id, chapter_id, number: chapter_id, title: '', display_title: '', url: '', volume: 0, volume_title: null, has_content: true })),
  count: 350,
  total_pages: 4,
  page: pageNumber,
  next: pageNumber >= 4 ? null : `https://api.test/chapters/?page=${pageNumber + 1}`,
  previous: pageNumber === 1 ? null : pageNumber === 2 ? 'https://api.test/chapters/' : `https://api.test/chapters/?page=${pageNumber - 1}`,
  novel_id: 'novel-1',
  novel_title: 'Rising',
  novel_slug: 'rising',
  source_id: 'source-1',
  source_name: 'site',
  source_slug: 'site',
  source_overview_image_url: null,
  is_dmca: false,
  has_volumes: false,
});

describe('pageRange', () => {
  it('is empty for an empty list or an empty range', () => {
    expect(pageRange(0, 10, 0)).toEqual([1, 0]);
    expect(pageRange(50, 50, 350)).toEqual([1, 0]);
  });

  it('gives the first page for rows at the top', () => {
    expect(pageRange(0, 10, 350)).toEqual([1, 1]);
  });

  it('spans two pages when the rows cross a page boundary', () => {
    expect(pageRange(95, 105, 350)).toEqual([1, 2]);
  });

  it('clamps the end to the count', () => {
    expect(pageRange(300, 500, 350)).toEqual([4, 4]);
  });
});

describe('chapterIndex', () => {
  it('gives the index in the whole list of a chapter on page 3', () => {
    expect(chapterIndex(page(3, [201, 202, 203]), 202)).toBe(201);
  });

  it('reads the page number of page 2 and of the last page from the declared page', () => {
    expect(chapterIndex(page(2, [101]), 101)).toBe(100);
    expect(chapterIndex(page(4, [301]), 301)).toBe(300);
  });

  it('gives null when the chapter is not on the page', () => {
    expect(chapterIndex(page(3, [201, 202, 203]), 999)).toBeNull();
  });
});
