// Aliases of the generated comment types (src/generated/api/model); the API is the source of truth.
import type { AddCommentInputRequest } from '../generated/api/model/addCommentInputRequest';
import type { ChapterTopComment } from '../generated/api/model/chapterTopComment';
import type { CommentThread } from '../generated/api/model/commentThread';
import type { ProfileCommentProfile } from '../generated/api/model/profileCommentProfile';

// A comment as the comment threads show it (novel and chapter comment lists, with their replies)
export type Comment = CommentThread;

export type CommentFormData = AddCommentInputRequest;

// A comment in a user's profile, which also names the novel or chapter it was written on
export type ProfileComment = ProfileCommentProfile;

// The top comment of a chapter, as the chapter content payload gives it; the message is null for a spoiler
export type CommentPreview = ChapterTopComment;
