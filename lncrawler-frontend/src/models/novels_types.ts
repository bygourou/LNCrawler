// Aliases of the generated novel types (src/generated/api/model); the API is the source of truth.
// Each alias names the payload the UI reads: a card, a library row, a source page, or a chapter.
import type { ChapterCard } from '../generated/api/model/chapterCard';
import type { ChapterCardSourceChaptersExtrasPage } from '../generated/api/model/chapterCardSourceChaptersExtrasPage';
import type { ChapterContent as GeneratedChapterContent } from '../generated/api/model/chapterContent';
import type { NovelCard } from '../generated/api/model/novelCard';
import type { NovelCardSearchNovelsExtrasPage } from '../generated/api/model/novelCardSearchNovelsExtrasPage';
import type { NovelDetail as GeneratedNovelDetail } from '../generated/api/model/novelDetail';
import type { NovelSourceCard } from '../generated/api/model/novelSourceCard';
import type { NovelSourceLibrary } from '../generated/api/model/novelSourceLibrary';
import type { NovelSourceSummary } from '../generated/api/model/novelSourceSummary';
import type { SimilarNovelCard } from '../generated/api/model/similarNovelCard';
import type { SourceDetail } from '../generated/api/model/sourceDetail';

// A novel card: the list payload (catalogue, home, search, reading lists).
export type Novel = NovelCard;

export type LibrarySource = NovelSourceLibrary;

// What the source page can render: the full source (the detail fetch), or the preview a home card or a
// library card hands over in router state (see isFullSource).
export type SourceView = SourceDetail | CardSource | LibrarySource;

// A home card's source (the card profile, as the home page's recently updated list sends it).
export type CardSource = NovelSourceCard;

// A row of a novel's source list (the summary profile, nested in NovelDetail.sources).
export type SourceSummary = NovelSourceSummary;

// The full source payload the source page reads (the API's 'detail' profile).
export type NovelFromSource = SourceDetail;

export type NovelDetail = GeneratedNovelDetail;

export type SimilarNovel = SimilarNovelCard;

export type ChapterContent = GeneratedChapterContent;

// The fields the reader shows for a chapter that is not available.
export type UnavailableChapterInfo = Pick<
  GeneratedChapterContent,
  'chapter_id' | 'number' | 'title' | 'display_title' | 'novel_title' | 'prev_chapter' | 'next_chapter'
>;

// A chapter row of a source's chapter list.
export type Chapter = ChapterCard;

// One page of a source's chapter list, as the chapters endpoint returns it.
export type NovelChaptersResponse = ChapterCardSourceChaptersExtrasPage;

// One page of novel search results, with the adult matches the hide filter dropped
export type NovelSearchResponse = NovelCardSearchNovelsExtrasPage;
