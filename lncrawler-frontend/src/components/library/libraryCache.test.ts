import { describe, expect, it } from 'vitest';
import { inView } from './libraryCache';

describe('inView', () => {
  it('keeps every novel in the All view', () => {
    expect(inView(undefined, 'folder-1')).toBe(true);
    expect(inView('all', null)).toBe(true);
  });

  it('keeps only unfiled novels in the unfiled view', () => {
    expect(inView('unfiled', null)).toBe(true);
    expect(inView('unfiled', '')).toBe(true);
    expect(inView('unfiled', 'folder-1')).toBe(false);
  });

  it('keeps only the novels of the named folder', () => {
    expect(inView('folder-1', 'folder-1')).toBe(true);
    expect(inView('folder-1', 'folder-2')).toBe(false);
    expect(inView('folder-1', null)).toBe(false);
  });
});
