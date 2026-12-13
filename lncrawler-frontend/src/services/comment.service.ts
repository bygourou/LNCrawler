import api from './api';
import type { Comment, CommentFormData } from '@models/comments_types';
import type { Paginated } from '@models/pagination';

export interface CommentVoteSummary {
  id: string;
  upvotes: number;
  downvotes: number;
  vote_score: number;
}

export const commentService = {
  voteComment: async (
    commentId: string,
    voteType: 'up' | 'down'
  ): Promise<CommentVoteSummary> => {
    const response = await api.post(`/comments/${commentId}/vote/`, { vote_type: voteType });
    return response.data;
  },

  editComment: async (commentId: string, data: { message: string; contains_spoiler: boolean }) => {
    const response = await api.put(`/comments/${commentId}/edit/`, data);
    return response.data;
  },

  // Get one page of root comments of a novel, with their replies, highest score first
  getNovelComments: async (novelSlug: string, page = 1, pageSize = 20): Promise<Paginated<Comment>> => {
    const response = await api.get(`/novels/${novelSlug}/comments/`, { params: { page, page_size: pageSize } });
    return response.data;
  },

  // Add a comment to a novel; the created comment is returned
  addNovelComment: async (novelSlug: string, commentData: CommentFormData): Promise<Comment> => {
    const response = await api.post(`/novels/${novelSlug}/comments/add/`, commentData);
    return response.data;
  },

  // Get one page of root comments of a chapter, highest score first, shared by every source with this chapter number
  getChapterComments: async (
    novelSlug: string,
    sourceSlug: string,
    chapterNumber: number,
    page = 1,
    pageSize = 20,
  ): Promise<Paginated<Comment>> => {
    const response = await api.get(`/novels/${novelSlug}/${sourceSlug}/chapter/${chapterNumber}/comments/`, { params: { page, page_size: pageSize } });
    return response.data;
  },

  // Add a comment to a chapter; the created comment is returned
  addChapterComment: async (
    novelSlug: string,
    sourceSlug: string,
    chapterNumber: number,
    commentData: CommentFormData,
  ): Promise<Comment> => {
    const response = await api.post(
      `/novels/${novelSlug}/${sourceSlug}/chapter/${chapterNumber}/comments/add/`,
      commentData
    );
    return response.data;
  },
};
