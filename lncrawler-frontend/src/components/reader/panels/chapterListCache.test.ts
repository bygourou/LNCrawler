import { describe, it, expect, vi } from 'vitest';
import type { NovelChaptersResponse } from '@models/novels_types';
import { CHAPTER_LIST_TTL_MS, createChapterListCache, type ChapterPageRequest } from './chapterListCache';

// A source of 35 chapters, 10 per page; `around` answers the page holding the chapter number,
// which the response declares in its `page` field.
const response = (page: number, search = ''): NovelChaptersResponse => {
  const totalPages = search ? 1 : 4;
  return {
    results: [{ id: page, chapter_id: page, number: page, title: '', display_title: '', url: '', volume: 0, volume_title: null, has_content: true }],
    count: search ? 7 : 35,
    total_pages: totalPages,
    page,
    next: page >= totalPages ? null : `https://api.test/chapters/?page=${page + 1}`,
    previous: page === 1 ? null : page === 2 ? 'https://api.test/chapters/' : `https://api.test/chapters/?page=${page - 1}`,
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
};

const setup = () => {
  let clock = 0;
  const fetchPage = vi.fn((request: ChapterPageRequest) => Promise.resolve(
    request.around !== undefined
      ? response(Math.ceil(request.around / 10) || 1)
      : response(request.page ?? 1, request.search),
  ));
  const cache = createChapterListCache(fetchPage, () => clock);
  const request = { novelSlug: 'rising', sourceSlug: 'site' };
  return { cache, fetchPage, request, advance: (ms: number) => { clock += ms; } };
};

describe('chapterListCache', () => {
  it('reopening within the TTL at the same chapter makes no request', async () => {
    const { cache, fetchPage, request } = setup();
    await cache.load({ ...request, around: 25 });
    await cache.load({ ...request, around: 25 });
    expect(fetchPage).toHaveBeenCalledTimes(1);
  });

  it('a page loaded before is not fetched again, even when opened by another chapter', async () => {
    const { cache, fetchPage, request } = setup();
    await cache.load({ ...request, around: 25 }); // page 3
    const again = await cache.load({ ...request, page: 3 });
    expect(again.page).toBe(3);
    expect(fetchPage).toHaveBeenCalledTimes(1);
  });

  it('refetches a listing older than the TTL on the next open', async () => {
    const { cache, fetchPage, request, advance } = setup();
    await cache.load({ ...request, around: 25 });
    advance(CHAPTER_LIST_TTL_MS);
    await cache.load({ ...request, around: 25 });
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });

  it('shares one in-flight request between concurrent callers', async () => {
    const { cache, fetchPage, request } = setup();
    const [a, b] = await Promise.all([
      cache.load({ ...request, page: 2 }),
      cache.load({ ...request, page: 2 }),
    ]);
    expect(a).toBe(b);
    expect(fetchPage).toHaveBeenCalledTimes(1);
  });

  it('does not cache a failed request', async () => {
    const { cache, fetchPage, request } = setup();
    fetchPage.mockRejectedValueOnce(new Error('offline'));
    await expect(cache.load({ ...request, page: 2 })).rejects.toThrow('offline');
    await cache.load({ ...request, page: 2 });
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });

  it('keeps search results per query', async () => {
    const { cache, fetchPage, request } = setup();
    await cache.load({ ...request, search: 'dragon' });
    await cache.load({ ...request, search: 'elf' });
    await cache.load({ ...request, search: ' dragon ' });
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });

  it('ignores around while searching and loads page 1 of the results', async () => {
    const { cache, fetchPage, request } = setup();
    const result = await cache.load({ ...request, search: 'Chapter 3', around: 25 });
    expect(result.page).toBe(1);
    expect(fetchPage).toHaveBeenCalledWith(expect.objectContaining({ page: 1, search: 'Chapter 3' }));
  });

  it('keeps each source in its own listing', async () => {
    const { cache, fetchPage, request } = setup();
    await cache.load({ ...request, page: 1 });
    await cache.load({ ...request, sourceSlug: 'other', page: 1 });
    expect(fetchPage).toHaveBeenCalledTimes(2);
  });

  it('peek returns nothing before a load and the stored page after it, without sending a request', async () => {
    const { cache, fetchPage, request } = setup();
    expect(cache.peek({ ...request, page: 2 })).toBeUndefined();
    await cache.load({ ...request, page: 2 });
    expect(cache.peek({ ...request, page: 2 })!.page).toBe(2);
    expect(fetchPage).toHaveBeenCalledTimes(1);
  });

  it('around another chapter of a loaded page makes no request', async () => {
    // Ten chapters a page: chapter n is on page ceil(n / 10)
    const pageOfTen = (page: number): NovelChaptersResponse => ({
      ...response(page),
      results: Array.from({ length: 10 }, (_, offset) => ({
        id: (page - 1) * 10 + offset + 1,
        chapter_id: (page - 1) * 10 + offset + 1,
        number: (page - 1) * 10 + offset + 1,
        title: '',
        display_title: '',
        url: '',
        volume: 0,
        volume_title: null,
        has_content: true,
      })),
    });
    const fetchPage = vi.fn((request: ChapterPageRequest) => Promise.resolve(
      pageOfTen(request.around !== undefined ? Math.ceil(request.around / 10) : request.page ?? 1)));
    const cache = createChapterListCache(fetchPage, () => 0);
    const request = { novelSlug: 'rising', sourceSlug: 'site' };
    await cache.load({ ...request, around: 25 }); // page 3
    const next = await cache.load({ ...request, around: 28 });
    expect(next.page).toBe(3);
    expect(cache.peek({ ...request, around: 21 })!.page).toBe(3);
    expect(fetchPage).toHaveBeenCalledTimes(1);
  });

  it('a page past the end (404) drops the listing, so the next load refetches it', async () => {
    const { cache, fetchPage, request } = setup();
    await cache.load({ ...request, page: 4 });
    fetchPage.mockRejectedValueOnce(Object.assign(new Error('past the end'), { response: { status: 404 } }));
    await expect(cache.load({ ...request, page: 5 })).rejects.toThrow('past the end');
    expect(cache.peek({ ...request, page: 4 })).toBeUndefined();
    await cache.load({ ...request, page: 4 });
    expect(fetchPage).toHaveBeenCalledTimes(3);
  });
});
