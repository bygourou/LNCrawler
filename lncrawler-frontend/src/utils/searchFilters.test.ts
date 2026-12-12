import { describe, expect, it } from 'vitest';
import { parseSearchFilters } from './searchFilters';

// The genre chip links to ?genre=<name>; the loader and the page must read it
// back from the URL the same way they read ?tag=.
describe('parseSearchFilters genre', () => {
    it('reads every genre value from the URL', () => {
        const sp = new URLSearchParams('genre=Fantasy&genre=Isekai');
        expect(parseSearchFilters(sp, []).genre).toEqual(['Fantasy', 'Isekai']);
    });

    it('defaults to no genres when the URL carries none', () => {
        expect(parseSearchFilters(new URLSearchParams('tag=Dragons'), []).genre).toEqual([]);
    });
});
