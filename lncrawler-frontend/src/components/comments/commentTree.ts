import type { Comment } from '@models/comments_types';
import type { CommentChapter } from '../../generated/api/model/commentChapter';
import type { CommentNovel } from '../../generated/api/model/commentNovel';

// The comment a post returns, in the shape the threads hold; a new comment has no replies yet,
// and the fields a novel comment does not carry are null
export function toCommentThread(created: CommentNovel | CommentChapter): Comment {
  return {
    ...created,
    replies: [],
    chapter_display_title: 'chapter_display_title' in created ? created.chapter_display_title : null,
    chapter_id: 'chapter_id' in created ? created.chapter_id : null,
    source_name: 'source_name' in created ? created.source_name : null,
    source_slug: 'source_slug' in created ? created.source_slug : null,
  };
}

// The chain of comments from a root down to the comment with `id`; null when it is not in the tree
export function findPath(roots: readonly Comment[], id: string): Comment[] | null {
  for (const root of roots) {
    if (root.id === id) return [root];
    const inner = root.replies ? findPath(root.replies, id) : null;
    if (inner) return [root, ...inner];
  }
  return null;
}

// Every reply under a comment, at any depth
export function countDescendants(comment: Comment): number {
  return (comment.replies ?? []).reduce((total, reply) => total + 1 + countDescendants(reply), 0);
}

// Adds `reply` at the start of the parent's replies, the server's order (newest first); only the nodes on the path are copied
export function insertReply(roots: Comment[], parentId: string, reply: Comment): Comment[] {
  return insertInto(roots, parentId, reply) ?? roots;
}

// Swaps in the comment with the same id; the replies already shown are kept, whatever the update carries
export function replaceComment(roots: Comment[], updated: Comment): Comment[] {
  return replaceIn(roots, updated) ?? roots;
}

// The list with the reply added, or null when the parent is not in this list
function insertInto(list: readonly Comment[], parentId: string, reply: Comment): Comment[] | null {
  for (let index = 0; index < list.length; index++) {
    const node = list[index];
    let next: Comment | null = null;
    if (node.id === parentId) {
      next = { ...node, replies: [reply, ...(node.replies ?? [])] };
    } else if (node.replies) {
      const replies = insertInto(node.replies, parentId, reply);
      if (replies) next = { ...node, replies };
    }
    if (next) {
      const replacement = next;
      return list.map((item, i) => (i === index ? replacement : item));
    }
  }
  return null;
}

// The list with the node replaced, or null when no node has that id
function replaceIn(list: readonly Comment[], updated: Comment): Comment[] | null {
  for (let index = 0; index < list.length; index++) {
    const node = list[index];
    let next: Comment | null = null;
    if (node.id === updated.id) {
      next = { ...updated, replies: node.replies };
    } else if (node.replies) {
      const replies = replaceIn(node.replies, updated);
      if (replies) next = { ...node, replies };
    }
    if (next) {
      const replacement = next;
      return list.map((item, i) => (i === index ? replacement : item));
    }
  }
  return null;
}
