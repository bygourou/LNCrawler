import { describe, expect, it } from 'vitest';
import type { TFunction } from 'i18next';
import { genreNames, sourceMetadata, translationTypeLabel, workTypeLabel } from './sourceMetadata';

// The translator, minus i18next: the key itself is what the assertions compare
const t = ((key: string) => key) as unknown as TFunction;

describe('workTypeLabel / translationTypeLabel', () => {
    it('translates a known value', () => {
        expect(workTypeLabel('light_novel', t)).toBe('novelSources.workType.lightNovel');
        expect(translationTypeLabel('fan_tl', t)).toBe('novelSources.translationType.fanTl');
    });

    it('renders nothing for a source that has no value', () => {
        // 'unknown' is what a v2 row reads, and what the crawler writes when it saw nothing
        expect(workTypeLabel('unknown', t)).toBe('');
        expect(workTypeLabel(null, t)).toBe('');
        expect(workTypeLabel(undefined, t)).toBe('');
        expect(workTypeLabel('', t)).toBe('');
        expect(workTypeLabel('  ', t)).toBe('');
        expect(translationTypeLabel('unknown', t)).toBe('');
        expect(translationTypeLabel(null, t)).toBe('');
    });

    it('shows a value the frontend does not know yet as it comes', () => {
        expect(workTypeLabel('audio_drama', t)).toBe('audio_drama');
    });
});

describe('genreNames', () => {
    it('passes the API names through', () => {
        expect(genreNames(['Fantasy', 'Romance'])).toEqual(['Fantasy', 'Romance']);
    });

    it('drops blanks, and gives an empty list for a v2 source', () => {
        expect(genreNames(['Fantasy', '', '  '])).toEqual(['Fantasy']);
        expect(genreNames([])).toEqual([]);
        expect(genreNames(null)).toEqual([]);
        expect(genreNames(undefined)).toEqual([]);
    });
});

describe('sourceMetadata', () => {
    it('has nothing to show for a v2 source', () => {
        // A v2 row: no genres, and 'unknown' for both types
        expect(sourceMetadata({ work_type: 'unknown', translation_type: 'unknown', genres: [] }, t)).toEqual({
            workType: '',
            translationType: '',
            genres: [],
        });
        // A payload that omits them altogether
        expect(sourceMetadata({}, t)).toEqual({ workType: '', translationType: '', genres: [] });
    });

    it('has all three for a v3 source', () => {
        expect(
            sourceMetadata(
                { work_type: 'web_novel', translation_type: 'official_tl', genres: ['Fantasy', 'Isekai'] },
                t,
            ),
        ).toEqual({
            workType: 'novelSources.workType.webNovel',
            translationType: 'novelSources.translationType.officialTl',
            genres: ['Fantasy', 'Isekai'],
        });
    });

    it('keeps only the fields the source has', () => {
        expect(sourceMetadata({ work_type: 'fanfic', genres: ['Comedy'] }, t)).toEqual({
            workType: 'novelSources.workType.fanfic',
            translationType: '',
            genres: ['Comedy'],
        });
    });
});
