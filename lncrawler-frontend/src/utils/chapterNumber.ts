import type { Chapter } from '@models/novels_types';

// The number a chapter row shows: the API's `number`, which is the number the source
// gave or the parser read, and the position when the source gave none. `chapter_id` is the
// position and the key of the chapter's URL, never its label: a v3 source's rows would then read
// 1..N while the site's own numbers may differ (a mid-list insertion, a decimal interlude).
//
// Not locale-formatted: a decimal stays `5.5` for a French reader. The row's title next to it is the
// API's `display_title`, built in the novel's language from the same number, and the column is
// tabular and width-bounded, so a UI-locale `5,5` would disagree with the title and with the cell.
export const chapterNumberLabel = (chapter: Pick<Chapter, 'chapter_id' | 'number'>): string =>
    String(chapter.number);
