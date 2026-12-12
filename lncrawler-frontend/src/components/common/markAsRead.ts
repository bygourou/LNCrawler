import { LibraryNovel } from '@models/novels_types';

/** True when the novel has chapters the user has not read yet. */
export const hasUnreadChapters = (novel: LibraryNovel): boolean => {
  if (novel.reading_history) return novel.reading_history.unread_chapters > 0;
  return Boolean(novel.is_bookmarked && novel.suggested_source?.latest_available_chapter);
};

/** Unread chapter count shown on the cover, or null when there is none. */
export const getUnreadChapterCount = (novel: LibraryNovel): number | null => {
  if (novel.reading_history) {
    // Only chapters with content count (backend supplies the count), so
    // gaps left by failed downloads don't inflate the badge.
    const unread = novel.reading_history.unread_chapters;
    if (unread === undefined || unread === null) {
      return null;
    }
    return unread > 0 ? unread : null;
  }
  if (novel.is_bookmarked && novel.suggested_source) {
    const available = novel.suggested_source.available_chapters_count
      ?? novel.suggested_source.latest_available_chapter?.chapter_id;
    return available && available > 0 ? available : null;
  }
  return null;
};

/** Source slug and chapter number to mark as read, or null if none can be resolved. */
export interface MarkAsReadTarget {
  sourceSlug: string;
  chapterNumber: number;
}

export const getMarkAsReadTarget = (
  novel: LibraryNovel
): MarkAsReadTarget | null => {
  let sourceSlug: string;
  let chapterNumber: number;
  if (novel.reading_history) {
    sourceSlug = novel.reading_history.source_slug || novel.suggested_source?.source_slug || '';
    chapterNumber = novel.reading_history.source_latest_chapter?.chapter_id ||
                    novel.reading_history.current_chapter?.chapter_id || 0;
  } else {
    sourceSlug = novel.suggested_source?.source_slug || '';
    chapterNumber = novel.suggested_source?.latest_available_chapter?.chapter_id || 0;
  }
  return sourceSlug && chapterNumber > 0 ? { sourceSlug, chapterNumber } : null;
};
