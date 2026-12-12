import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import type { Chapter } from '@models/novels_types';
import { ChapterRow } from './ChapterRow';

// RTL's automatic cleanup only runs with vitest globals, which this repo does not enable
afterEach(cleanup);

const chapter = (overrides: Partial<Chapter>): Chapter => ({
  id: 'chapter-1',
  chapter_id: 1,
  number: 1,
  title: 'A chapter',
  display_title: 'Chapter 1: A chapter',
  url: 'https://example.com/chapter-1',
  volume: 0,
  volume_title: null,
  has_content: true,
  ...overrides,
});

const renderRow = (overrides: Partial<Chapter>) => {
  const { container } = render(
    <ChapterRow chapter={chapter(overrides)} index={0} tabIndex={0} isCurrent={false} volumeStart={false} onClick={() => {}} />,
  );
  // The row's first span is the number column, the second the title
  return container.querySelectorAll('span');
};

describe('ChapterRow number column', () => {
  it('shows the parsed number, not the position', () => {
    const spans = renderRow({ chapter_id: 40, number: 273 });
    expect(spans[0]?.textContent).toBe('273');
    expect(spans[1]?.textContent).toBe('Chapter 1: A chapter');
  });

  it('shows a position when that is the number the API sent', () => {
    expect(renderRow({ chapter_id: 12, number: 12 })[0]?.textContent).toBe('12');
  });

  it('shows a decimal number as the API sends it', () => {
    expect(renderRow({ chapter_id: 8, number: 5.5 })[0]?.textContent).toBe('5.5');
  });

  it('never renders the position as the number', () => {
    const row = renderRow({ chapter_id: 40, number: 273 });
    expect(row[0]?.textContent).not.toBe('40');
  });
});
