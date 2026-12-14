import { useLocation } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { getGetSourceDetailQueryKey, getGetSourceDetailQueryOptions } from '../../../generated/api/endpoints/novels/novels';
import { useUsersBookmarksNovelsAddCreate, useUsersBookmarksNovelsRemoveDestroy } from '../../../generated/api/endpoints/users/users';
import { useNotification } from '@context/NotificationContext';
import { SourceView, NovelFromSource, NovelDetail as INovelDetail, Novel as INovel } from '@models/novels_types';
import { isFullSource } from './sourceView';
import { useLanguage } from '@context/LanguageContext';
import { invalidateNovelQueries } from '../../../queryClient';

export type NovelRatingState = { avg_rating: number | null, rating_count: number, user_rating: number | null };

export function useSourceDetail(novelSlug: string | undefined, sourceSlug: string | undefined) {
  const { t } = useTranslation();
  const { notify } = useNotification();
  const queryClient = useQueryClient();
  const { contentLanguages, languageFilterEnabled } = useLanguage();
  const languages = languageFilterEnabled ? contentLanguages : [];
  const location = useLocation();
  // Router state from the card that navigated here: any part of the novel, and the source (a library
  // card sends only its preview, see SourceView).
  const linkState = location.state as { novel?: Partial<INovel>; source?: SourceView | null } | null;
  // The card's novel, when it is the one this URL shows: its bookmark and DMCA state show before the fetch.
  const linkNovel = linkState?.novel && linkState.novel.slug === novelSlug ? linkState.novel : null;

  // Metadata already fetched by the list card that navigated here. Only trust
  // it when it matches the URL, since the card link may point to the source the
  // user has a reading history on rather than the suggested source.
  const getPrefetchedSource = (): SourceView | null => {
    if (!novelSlug || !sourceSlug) return null;
    const s = linkState?.source;
    if (s && s.source_slug === sourceSlug && s.novel_slug === novelSlug) return s;
    const n = linkState?.novel;
    if (n && n.slug === novelSlug) {
      return [n.reading_source, n.suggested_source].find(
        (cand) => cand?.source_slug === sourceSlug && cand?.novel_slug === novelSlug
      ) ?? null;
    }
    return null;
  };

  // The source page is keyed by route and languages, so a remount (back/forward, return) reuses the cached page.
  const query = useQuery({
    ...getGetSourceDetailQueryOptions(novelSlug ?? '', sourceSlug ?? '', { languages }),
    enabled: Boolean(novelSlug && sourceSlug),
  });

  // Until the fetch answers, the card's preview is shown. A failed fetch keeps a full preview and drops a partial one.
  const preview = getPrefetchedSource();
  const novel: INovelDetail | null = query.data?.data.novel ?? null;
  const source: SourceView | null = query.data?.data ?? (query.isError && !isFullSource(preview) ? null : preview);
  const error = query.isError && !source ? t('sourceDetail.loadFailed') : null;
  const loading = query.isPending && !query.isError;

  const novelRating: NovelRatingState = novel
    ? { avg_rating: novel.avg_rating, rating_count: novel.rating_count, user_rating: novel.user_rating }
    : { avg_rating: linkState?.novel?.avg_rating ?? null, rating_count: linkState?.novel?.rating_count ?? 0, user_rating: null };
  const isBookmarked = novel ? Boolean(novel.is_bookmarked) : Boolean(linkNovel?.is_bookmarked);

  // A bookmark or rating changes the novel payload the page reads: refetch the novel's pages.
  const onNovelChanged = () => {
    if (novelSlug) void invalidateNovelQueries(novelSlug);
  };
  const addBookmark = useUsersBookmarksNovelsAddCreate({ mutation: { onSuccess: onNovelChanged } });
  const removeBookmark = useUsersBookmarksNovelsRemoveDestroy({ mutation: { onSuccess: onNovelChanged } });
  const bookmarking = addBookmark.isPending || removeBookmark.isPending;

  // Local edits to the open page (mark-as-read) go into the cached page, so a later remount keeps them.
  const updateSource = (update: (prev: NovelFromSource) => NovelFromSource) => {
    if (!novelSlug || !sourceSlug) return;
    queryClient.setQueryData(
      getGetSourceDetailQueryKey(novelSlug, sourceSlug, { languages }),
      (old) => (old ? { ...old, data: update(old.data) } : old),
    );
  };

  const handleToggleBookmark = async () => {
    if (!novelSlug || bookmarking) return;
    try {
      if (isBookmarked) {
        await removeBookmark.mutateAsync({ novelSlug });
      } else {
        await addBookmark.mutateAsync({ novelSlug });
      }
    } catch (err) {
      console.error('Error toggling bookmark:', err);
    }
  };

  const handleShare = () => {
    if (navigator.share) {
      navigator.share({
        title: source?.title || t('common.share'),
        url: window.location.href,
      }).catch((error) => console.log('Error sharing:', error));
    } else {
      navigator.clipboard.writeText(window.location.href)
        .then(() => notify({ message: t('readingLists.linkCopied'), severity: 'success' }))
        .catch((error) => console.error('Error copying link:', error));
    }
  };

  const isDmca = Boolean(novel ? novel.is_dmca : linkNovel?.is_dmca);

  return { source, updateSource, novel, loading, error, novelRating, isBookmarked, isDmca, bookmarking, handleToggleBookmark, handleShare };
}
