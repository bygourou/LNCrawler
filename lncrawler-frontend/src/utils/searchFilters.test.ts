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

// An unknown sort falls back to the backend default together with its order, so the
// request never pairs a sort the API does not know with the wrong direction.
describe('parseSearchFilters sort', () => {
    it('keeps a known sort and its order', () => {
        const filters = parseSearchFilters(new URLSearchParams('sort_by=title'), []);
        expect(filters.sort_by).toBe('title');
        expect(filters.sort_order).toBe('asc');
    });

    it('falls back to popularity, descending, for an unknown sort', () => {
        const filters = parseSearchFilters(new URLSearchParams('sort_by=bogus'), []);
        expect(filters.sort_by).toBe('popularity');
        expect(filters.sort_order).toBe('desc');
    });
});
