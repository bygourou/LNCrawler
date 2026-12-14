// Aliases of the generated reading-list types (src/generated/api/model); the API is the source of truth.
import type { ReadingListCard } from '../generated/api/model/readingListCard';
import type { ReadingListCardPage } from '../generated/api/model/readingListCardPage';
import type { ReadingListCollaborator as GeneratedReadingListCollaborator } from '../generated/api/model/readingListCollaborator';
import type { ReadingListItem as GeneratedReadingListItem } from '../generated/api/model/readingListItem';

// A list as the card profile sends it (lists pages, profile tab, "add to list" dialog)
export type ReadingList = ReadingListCard;

// The single-list page: the same list with its items and collaborators
export type { ReadingListDetail } from '../generated/api/model/readingListDetail';

export type ReadingListResponse = ReadingListCardPage;

export type ReadingListItem = GeneratedReadingListItem;

export type ReadingListCollaborator = GeneratedReadingListCollaborator;
