import { useCommentsVoteCreate } from '../../generated/api/endpoints/comments/comments';
import type { Comment } from '@models/comments_types';

// The API sends the vote as a string; only 'up' and 'down' are votes
const voteOf = (userVote: string | null): 'up' | 'down' | null =>
  userVote === 'up' || userVote === 'down' ? userVote : null;

// Vote counts and the current user's vote on a comment, with the action to vote.
// The counts are read from the comment the list holds; `onVoted` receives the comment with the new counts and vote.
export const useCommentVote = (comment: Comment, onVoted?: (comment: Comment) => void) => {
  const voteComment = useCommentsVoteCreate();

  const vote = async (voteType: 'up' | 'down') => {
    if (voteComment.isPending) return;
    try {
      const { data: updatedCommentData } = await voteComment.mutateAsync({
        commentId: comment.id,
        data: { vote_type: voteType },
      });
      // The response carries the resulting vote (null when the same vote was
      // clicked again to remove it), so the cache follows it, not the click.
      onVoted?.({
        ...comment,
        upvotes: updatedCommentData.upvotes,
        downvotes: updatedCommentData.downvotes,
        user_vote: voteOf(updatedCommentData.user_vote),
      });
    } catch (error) {
      console.error('Failed to vote on comment:', error);
    }
  };

  return {
    upvotes: comment.upvotes,
    downvotes: comment.downvotes,
    currentVote: voteOf(comment.user_vote),
    isVoting: voteComment.isPending,
    vote,
  };
};

export type CommentVote = ReturnType<typeof useCommentVote>;
