import type { TFunction } from 'i18next';
import type { NovelFromSource } from '@models/novels_types';

// The two fixed vocabularies the crawler records and the API exposes on the source's
// detail profile, mapped to their key suffix under `novelSources`. A value the frontend does not
// know yet is shown as it comes, the way `editionLabel` does it.
const WORK_TYPE_KEYS: Record<string, string> = {
    web_novel: 'webNovel',
    light_novel: 'lightNovel',
    published_novel: 'publishedNovel',
    fanfic: 'fanfic',
};

const TRANSLATION_TYPE_KEYS: Record<string, string> = {
    original: 'original',
    fan_tl: 'fanTl',
    official_tl: 'officialTl',
    mtl: 'mtl',
};

// A value the source has nothing to say about. A v2 row reads 'unknown' for both fields.
const isUnset = (value: string) => value === '' || value.toLowerCase() === 'unknown';

const label = (keys: Record<string, string>, prefix: string, value: string | null | undefined, t: TFunction): string => {
    const raw = (value ?? '').trim();
    if (isUnset(raw)) return '';
    const suffix = keys[raw.toLowerCase()];
    return suffix ? t(`${prefix}.${suffix}`) : raw;
};

export const workTypeLabel = (value: string | null | undefined, t: TFunction): string =>
    label(WORK_TYPE_KEYS, 'novelSources.workType', value, t);

export const translationTypeLabel = (value: string | null | undefined, t: TFunction): string =>
    label(TRANSLATION_TYPE_KEYS, 'novelSources.translationType', value, t);

// The source's genres, as the API names them: the raw tag names the vote flagged `is_genre`.
// A source with none flagged passes none through, so the caller renders nothing.
export const genreNames = (genres: readonly string[] | null | undefined): string[] =>
    (genres ?? []).map((name) => name.trim()).filter(Boolean);

export const sourceMetadata = (
    source: Partial<Pick<NovelFromSource, 'genres' | 'work_type' | 'translation_type'>>,
    t: TFunction,
): { workType: string; translationType: string; genres: string[] } => ({
    workType: workTypeLabel(source.work_type, t),
    translationType: translationTypeLabel(source.translation_type, t),
    genres: genreNames(source.genres),
});
