import { describe, expect, it } from 'vitest';
import { chapterNumberLabel } from './chapterNumber';

// The row's label is the API's number; the position is only the URL's key
describe('chapterNumberLabel', () => {
    it('shows the parsed number rather than the position', () => {
        // A site that starts numbering after a teaser, or an import that inserted chapters mid-list
        expect(chapterNumberLabel({ chapter_id: 40, number: 273 })).toBe('273');
    });

    it('shows a decimal interlude as the API sends it', () => {
        expect(chapterNumberLabel({ chapter_id: 8, number: 5.5 })).toBe('5.5');
    });

    it('shows a chapter numbered zero', () => {
        // The seed's source numbers from "Chương 00"; 0 is falsy but not missing
        expect(chapterNumberLabel({ chapter_id: 1, number: 0 })).toBe('0');
    });

    it('shows the position of a chapter the source could not number', () => {
        // The API falls back to the position, so the row reads 12 whatever the site does
        expect(chapterNumberLabel({ chapter_id: 12, number: 12 })).toBe('12');
    });

});
