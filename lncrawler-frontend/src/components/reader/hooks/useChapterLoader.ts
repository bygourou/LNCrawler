import { useState, useEffect, useRef, useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import { useQueryClient } from '@tanstack/react-query';
import { ChapterContent as IChapterContent, UnavailableChapterInfo } from '@models/novels_types';
import { bumpChapterCommentCount, chapterContentOptions } from './chapterContentQuery';
import { isChapterOfNovel, withCommentAdded } from './chapterComments';
import { handleChapterFailure } from './chapterErrors';

interface ChapterLoaderOptions {
  novelSlug?: string;
  sourceSlug?: string;
  chapterNumber?: string;
  // Called as a new chapter starts loading, before its text is on screen
  onLoadStart: () => void;
  // A chapter already on the page (infinite mode): the route switches to it without a load
  findOnPage?: (chapterNumber: number) => IChapterContent | null;
}

// Fetches the chapter for the route and preloads the next one, through the query cache
export function useChapterLoader({ novelSlug, sourceSlug, chapterNumber, onLoadStart, findOnPage }: ChapterLoaderOptions) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [chapter, setChapter] = useState<IChapterContent | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [unavailableChapter, setUnavailableChapter] = useState<UnavailableChapterInfo | null>(null);
  // Request id of the load that set `chapter`; an in-place switch keeps it
  const [loadId, setLoadId] = useState(0);

  // A chapter already cached (preloaded or read before) answers at once; a request in flight is shared
  const fetchChapterContent = useCallback(async (novel: string, source: string, chapterNum: number): Promise<IChapterContent> => {
    const response = await queryClient.fetchQuery(chapterContentOptions(novel, source, chapterNum));
    return response.data;
  }, [queryClient]);

  // Tags each chapter fetch so a slow older request can't overwrite a newer one
  const loadRequestIdRef = useRef(0);
  // Kept current so the effect below keeps its route-param deps
  const findOnPageRef = useRef(findOnPage);
  findOnPageRef.current = findOnPage;

  useEffect(() => {
    const loadCurrentChapter = async () => {
      if (!novelSlug || !sourceSlug || !chapterNumber) return;

      const chapterNo = parseInt(chapterNumber);
      const onPage = findOnPageRef.current?.(chapterNo);
      if (onPage) {
        // Cancels a load still in flight, which would otherwise leave the spinner on
        ++loadRequestIdRef.current;
        setError(null);
        setUnavailableChapter(null);
        setLoading(false);
        setChapter(onPage);
        return;
      }

      const requestId = ++loadRequestIdRef.current;
      setError(null);
      setUnavailableChapter(null);
      setLoading(true);
      onLoadStart();
      try {
        const chapterData = await fetchChapterContent(novelSlug, sourceSlug, chapterNo);
        // Ignore a stale response if the user navigated to another chapter.
        if (requestId !== loadRequestIdRef.current) return;
        setChapter(chapterData);
        setLoadId(requestId);

        // Preloads the next chapter into the query cache, so reading on from here shows at once
        if (chapterData.next_chapter) {
          void queryClient.prefetchQuery(chapterContentOptions(novelSlug, sourceSlug, chapterData.next_chapter));
        }
      } catch (err) {
        if (requestId !== loadRequestIdRef.current) return;
        console.error('Error fetching chapter content:', err);
        handleChapterFailure(err, {
          dmca: () => setError(t('reader.dmcaUnavailable')),
          // The chapter exists but has no content: show the unavailable page
          // instead of a generic error, with working next/prev navigation.
          unavailable: (info) => {
            setChapter(null);
            setUnavailableChapter(info);
          },
          other: () => setError(t('reader.loadFailed')),
        });
      } finally {
        if (requestId === loadRequestIdRef.current) {
          setLoading(false);
        }
      }
    };

    void loadCurrentChapter();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- t/loader/onLoadStart/queryClient intentionally omitted; route params are the inputs
  }, [novelSlug, sourceSlug, chapterNumber]);

  // A comment posted to a chapter of this novel: the cached payloads and the chapter on screen count it
  const bumpCommentCount = useCallback((chapterNumber: number) => {
    if (!novelSlug) return;
    bumpChapterCommentCount(queryClient, novelSlug, chapterNumber);
    setChapter((current) => (current && isChapterOfNovel(current, novelSlug, chapterNumber)
      ? withCommentAdded(current)
      : current));
  }, [novelSlug, queryClient]);

  return { chapter, loading, error, unavailableChapter, loadId, bumpCommentCount, fetchChapterContent };
}
