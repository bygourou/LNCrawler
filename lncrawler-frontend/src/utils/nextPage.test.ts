import { describe, expect, it } from 'vitest';
import { nextPageOf } from './nextPage';

describe('nextPageOf', () => {
  it('reads the page of a next link', () => {
    expect(nextPageOf('https://api.example/chat/?page=3&page_size=100')).toBe(3);
  });

  it('is undefined on the last page', () => {
    expect(nextPageOf(null)).toBeUndefined();
  });

  it('is undefined when the link names no page', () => {
    expect(nextPageOf('https://api.example/chat/')).toBeUndefined();
  });
});
