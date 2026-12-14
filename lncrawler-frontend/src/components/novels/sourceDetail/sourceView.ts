import type { NovelFromSource, SourceView } from '@models/novels_types';

// The source page's full-only reads (tags, editors, counters, ...) exist only in the detail payload.
// `source_url` is that payload's marker: the card, library and summary shapes do not carry it.
export const isFullSource = (source: SourceView | null | undefined): source is NovelFromSource =>
  source != null && 'source_url' in source;

// The cover a source carries: the detail's cover, else the thumbnail of a card or a library row.
export const sourceCoverUrl = (source: SourceView): string | null | undefined =>
  isFullSource(source) ? source.cover_url : source.cover_min_url;
