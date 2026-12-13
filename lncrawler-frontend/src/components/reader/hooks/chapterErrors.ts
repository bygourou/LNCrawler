import type { UnavailableChapterInfo } from '@models/novels_types';
import { apiErrorCode, apiErrorContext } from '@utils/apiError';

export type ChapterLoadFailure =
  | { kind: 'dmca' }
  | { kind: 'unavailable'; info: UnavailableChapterInfo }
  | { kind: 'error' };

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const isOptionalNumber = (value: unknown): boolean =>
  value === undefined || value === null || typeof value === 'number';

// The context shape the unavailable-chapter page actually reads
const isUnavailableChapterInfo = (value: unknown): value is UnavailableChapterInfo =>
  isRecord(value) &&
  typeof value.chapter_id === 'number' &&
  typeof value.title === 'string' &&
  typeof value.display_title === 'string' &&
  typeof value.novel_title === 'string' &&
  isOptionalNumber(value.prev_chapter) &&
  isOptionalNumber(value.next_chapter);

// Tells a removed chapter (451), an empty one with its 404 page, and any other failure apart
export const classifyChapterError = (err: unknown): ChapterLoadFailure => {
  const status = (err as { response?: { status?: number } } | null)?.response?.status;
  const code = apiErrorCode(err);
  const info = apiErrorContext(err, isUnavailableChapterInfo);
  if (code === 'unavailable_for_legal_reasons' || status === 451) return { kind: 'dmca' };
  if (code === 'chapter_unavailable' && info) {
    return { kind: 'unavailable', info };
  }
  return { kind: 'error' };
};

export interface ChapterFailureHandlers<T> {
  dmca: () => T;
  unavailable: (info: UnavailableChapterInfo) => T;
  other: () => T;
}

// Runs the handler for the kind of failure a chapter load raised
export const handleChapterFailure = <T>(err: unknown, handlers: ChapterFailureHandlers<T>): T => {
  const failure = classifyChapterError(err);
  if (failure.kind === 'dmca') return handlers.dmca();
  if (failure.kind === 'unavailable') return handlers.unavailable(failure.info);
  return handlers.other();
};
