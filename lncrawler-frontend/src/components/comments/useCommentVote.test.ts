import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Comment } from '@models/comments_types';
import { createQueryWrapper } from '../../test/queryWrapper';
import { useCommentVote, type CommentVote } from './useCommentVote';

const { mutateAsync } = vi.hoisted(() => ({ mutateAsync: vi.fn() }));

vi.mock('../../generated/api/endpoints/comments/comments', () => ({
  useCommentsVoteCreate: () => ({ isPending: false, mutateAsync }),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const comment = (extra: Partial<Comment> = {}): Comment => ({
  id: 'c1',
  author_name: 'author',
  message: 'message',
  contains_spoiler: false,
  created_at: '2026-01-01T00:00:00Z',
  upvotes: 1,
  downvotes: 0,
  vote_score: 1,
  user: { id: 0, username: '', profile_pic: '' },
  edited: false,
  replies: [],
  user_vote: 'up',
  type: null,
  chapter_display_title: null,
  chapter_id: null,
  source_name: null,
  source_slug: null,
  ...extra,
});

let roots: Root[] = [];

// Renders the hook into a probe component and returns its latest value
const mount = (value: Comment, onVoted: (comment: Comment) => void) => {
  const latest: { current: CommentVote | null } = { current: null };
  const Probe = () => {
    latest.current = useCommentVote(value, onVoted);
    return null;
  };
  const Wrapper = createQueryWrapper();
  const root = createRoot(document.createElement('div'));
  roots.push(root);
  act(() => root.render(createElement(Wrapper, null, createElement(Probe))));
  return () => latest.current as CommentVote;
};

beforeEach(() => {
  mutateAsync.mockReset();
});

afterEach(() => {
  roots.forEach((root) => act(() => root.unmount()));
  roots = [];
});

describe('useCommentVote', () => {
  it('reports the vote toggled off by the response, not the clicked type', async () => {
    mutateAsync.mockResolvedValue({
      data: { id: 'c1', upvotes: 0, downvotes: 0, vote_score: 0, user_vote: null },
    });
    const onVoted = vi.fn();
    const hook = mount(comment(), onVoted);
    expect(hook().currentVote).toBe('up');

    await act(async () => {
      await hook().vote('up');
    });

    expect(onVoted).toHaveBeenCalledWith(
      expect.objectContaining({ upvotes: 0, downvotes: 0, user_vote: null }),
    );
  });

  it('reports the switched vote and counts from the response', async () => {
    mutateAsync.mockResolvedValue({
      data: { id: 'c1', upvotes: 0, downvotes: 1, vote_score: -1, user_vote: 'down' },
    });
    const onVoted = vi.fn();
    const hook = mount(comment(), onVoted);

    await act(async () => {
      await hook().vote('down');
    });

    expect(mutateAsync).toHaveBeenCalledWith({
      commentId: 'c1',
      data: { vote_type: 'down' },
    });
    expect(onVoted).toHaveBeenCalledWith(
      expect.objectContaining({ upvotes: 0, downvotes: 1, user_vote: 'down' }),
    );
  });
});
