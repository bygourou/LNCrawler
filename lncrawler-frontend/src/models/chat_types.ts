// Aliases of the generated chat types (src/generated/api/model); the API is the source of truth.
import type { ChatMessage as GeneratedChatMessage } from '../generated/api/model/chatMessage';
import type { ChatMessagePage } from '../generated/api/model/chatMessagePage';

export type ChatMessage = GeneratedChatMessage;

export type ChatPageResponse = ChatMessagePage;
