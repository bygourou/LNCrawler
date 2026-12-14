import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { NovelChaptersResponse } from '@models/novels_types';
import { novelService } from '@services/novel.service';
import type { QueryClient } from '@tanstack/react-query';
import { createQueryWrapper, createTestQueryClient } from '../../../test/queryWrapper';
import { loadChapterPage } from './chapterList';
import { useChapterPages } from './useChapterPages';

vi.mock('@services/novel.service', () => ({
  novelService: { getNovelChapters: vi.fn() },
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

type Options = Parameters<typeof useChapterPages>[0];
type Hook = ReturnType<typeof useChapterPages>;

const getChapters = vi.mocked(novelService.getNovelChapters);
let roots: Root[] = [];

// A page of 35 chapters, or a search that finds 7; a chapter number asked with `around` is on page 3,
// which the response declares in its `page` field.
const response = (page: number, search: string): NovelChaptersResponse => {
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

// Renders the hook into a probe component and returns a getter for its latest value, and a render with new options
const mount = (options: Options, client: QueryClient = createTestQueryClient()) => {
  const latest: { current: Hook | null } = { current: null };
  const Probe = (props: Options) => {
    latest.current = useChapterPages(props);
    return null;
  };
  const Wrapper = createQueryWrapper(client);
  const root = createRoot(document.createElement('div'));
  roots.push(root);
  const render = (props: Options) => act(() => root.render(createElement(Wrapper, null, createElement(Probe, props))));
  render(options);
  return { hook: () => latest.current as Hook, render };
};

// Lets the pending requests and the state updates they cause finish
const settle = () => act(async () => {
  await new Promise((resolve) => setTimeout(resolve, 0));
});

beforeEach(() => {
  getChapters.mockReset();
  getChapters.mockImplementation((_novel, _source, page = 1, _size, search = '', around) => Promise.resolve(
    response(around === undefined ? page : 3, search)));
});

afterEach(() => {
  roots.forEach((root) => act(() => root.unmount()));
  roots = [];
});

describe('useChapterPages', () => {
  it('shows a cached first page on the first render, with no request', async () => {
    const client = createTestQueryClient();
    await loadChapterPage(client, { novelSlug: 'cached', sourceSlug: 'site', around: 25 });
    const { hook } = mount({ novelSlug: 'cached', sourceSlug: 'site', currentChapterId: 25, query: '' }, client);
    expect(hook().view?.query).toBe('');
    expect(hook().view?.count).toBe(35);
    expect(getChapters).toHaveBeenCalledTimes(1);
  });

  it('keeps the old view and reports the failure when a new search fails', async () => {
    const { hook, render } = mount({ novelSlug: 'failing', sourceSlug: 'site', currentChapterId: 25, query: '' });
    await settle();
    getChapters.mockRejectedValueOnce(new Error('offline'));

    render({ novelSlug: 'failing', sourceSlug: 'site', currentChapterId: 25, query: 'dragon' });
    await settle();
    expect(hook().failed).toBe(true);
    expect(hook().view?.query).toBe('');
  });

  it('drops the first page of an older query that answers late', async () => {
    let answerDragon: (value: NovelChaptersResponse) => void = () => {};
    getChapters.mockImplementation(async (_novel, _source, page = 1, _size, search = '', around) => {
      if (search === 'dragon') return new Promise<NovelChaptersResponse>((resolve) => { answerDragon = resolve; });
      return response(around === undefined ? page : 3, search);
    });
    const { hook, render } = mount({ novelSlug: 'late', sourceSlug: 'site', currentChapterId: 25, query: '' });
    await settle();

    render({ novelSlug: 'late', sourceSlug: 'site', currentChapterId: 25, query: 'dragon' });
    render({ novelSlug: 'late', sourceSlug: 'site', currentChapterId: 25, query: 'elf' });
    await settle();
    expect(hook().view?.query).toBe('elf');

    answerDragon(response(1, 'dragon'));
    await settle();
    expect(hook().view?.query).toBe('elf');
  });

  it('reloads the first page only when a later page is past the end (404)', async () => {
    const { hook } = mount({ novelSlug: 'pagesfail', sourceSlug: 'site', currentChapterId: 25, query: '' });
    await settle();
    expect(getChapters).toHaveBeenCalledTimes(1);

    // A non-404 failure reports instead of reloading the first page.
    getChapters.mockRejectedValueOnce(Object.assign(new Error('boom'), { response: { status: 500 } }));
    hook().loadPages(4, 4);
    await settle();
    expect(hook().failed).toBe(true);
    expect(getChapters).toHaveBeenCalledTimes(2);

    // A 404 (the list shrank) reloads from the first page.
    getChapters.mockRejectedValueOnce(Object.assign(new Error('past the end'), { response: { status: 404 } }));
    hook().loadPages(4, 4);
    await settle();
    expect(getChapters).toHaveBeenCalledTimes(4);
    expect(hook().failed).toBe(false);
    expect(hook().view?.pages.get(3)).toBeDefined();
  });
});
