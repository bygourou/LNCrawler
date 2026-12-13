import { describe, expect, it } from 'vitest';
import { classifyChapterError } from './chapterErrors';

const info = {
  chapter_id: 7,
  title: 'Seven',
  display_title: 'Seven',
  novel_title: 'Novel',
  prev_chapter: 6,
  next_chapter: 8,
};

describe('classifyChapterError', () => {
  it('reports a 451 as a DMCA removal', () => {
    const body = { detail: 'Gone for legal reasons.', code: 'unavailable_for_legal_reasons' };
    expect(classifyChapterError({ response: { status: 451, data: body } })).toEqual({ kind: 'dmca' });
    expect(classifyChapterError({ response: { status: 451 } })).toEqual({ kind: 'dmca' });
  });

  it('reports a chapter_unavailable 404 as unavailable, info from the context', () => {
    const body = { detail: 'Chapter unavailable.', code: 'chapter_unavailable', context: info };
    expect(classifyChapterError({ response: { status: 404, data: body } }))
      .toEqual({ kind: 'unavailable', info });
  });

  it('reports a chapter_unavailable with a wrong-shape context as a generic error', () => {
    const wrongShapes: unknown[] = [
      { ...info, chapter_id: '7' },
      { ...info, display_title: 7 },
      { chapter_id: 7 },
      { revision: 5 },
    ];
    for (const context of wrongShapes) {
      const body = { detail: 'Chapter unavailable.', code: 'chapter_unavailable', context };
      expect(classifyChapterError({ response: { status: 404, data: body } })).toEqual({ kind: 'error' });
    }
  });

  it('reports anything else as a generic error', () => {
    const notFound = { detail: 'Not found.', code: 'not_found' };
    expect(classifyChapterError({ response: { status: 404, data: notFound } })).toEqual({ kind: 'error' });
    // The old shape (chapter info as the whole body, no code) is no longer read.
    expect(classifyChapterError({ response: { status: 404, data: info } })).toEqual({ kind: 'error' });
    expect(classifyChapterError({ response: { status: 500 } })).toEqual({ kind: 'error' });
  });

  it('reports a non-object error as a generic error', () => {
    expect(classifyChapterError(null)).toEqual({ kind: 'error' });
    expect(classifyChapterError('network down')).toEqual({ kind: 'error' });
  });
});
