import { getChatRetrieveInfiniteQueryOptions, type ChatRetrieveInfiniteQueryResult } from '../../generated/api/endpoints/chat/chat';
import { nextPageOf } from '@utils/nextPage';

// Messages per page: the loader's first page and the page's later pages must match
export const CHAT_PAGE_SIZE = 100;
export const CHAT_PAGE_PARAMS = { page_size: CHAT_PAGE_SIZE };

// Shared by the loader's prefetch and ChatPage's hook, so both read the same cache entry
export const chatMessagesQuery = {
  initialPageParam: 1,
  getNextPageParam: (last: ChatRetrieveInfiniteQueryResult) => nextPageOf(last.data.next),
};

// The chat list, newest first; each further page holds older messages
export const chatMessagesOptions = () => getChatRetrieveInfiniteQueryOptions(CHAT_PAGE_PARAMS, { query: chatMessagesQuery });
