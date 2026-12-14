import { Component, type ReactNode } from 'react';
import { Navigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import RedirectWithNotification from '@components/common/RedirectWithNotification';
import { getNovelSourcePath } from '@utils/Misc';
import { useGetNovelDetailSuspense } from '../../generated/api/endpoints/novels/novels';

// Only a 404 (the api.ts error contract: error.response.status) means the novel does not exist.
const isNotFound = (error: unknown) => (error as { response?: { status?: number } } | undefined)?.response?.status === 404;

// useSuspenseQuery throws a failed lookup to the nearest boundary: a missing novel shows the notice, any other failure is rethrown to the route's errorElement.
class LookupBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean; error: unknown }> {
  state = { failed: false, error: undefined as unknown };

  static getDerivedStateFromError(error: unknown) {
    return { failed: true, error };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    if (isNotFound(this.state.error)) return this.props.fallback;
    throw this.state.error;
  }
}

// The query was prefetched by novelRedirectLoader, so this suspends only while that request is still running.
const NovelLookup = ({ novelSlug, notFound }: { novelSlug: string; notFound: ReactNode }) => {
  const { data: response } = useGetNovelDetailSuspense(novelSlug);
  const target = getNovelSourcePath(response.data);
  return target ? <Navigate to={target} replace /> : notFound;
};

const NovelRedirect = () => {
  const { t } = useTranslation();
  const { novelSlug } = useParams<{ novelSlug: string }>();
  const notFound = <RedirectWithNotification to="/" message={t('notifications.novelNotFound')} />;
  if (!novelSlug) return notFound;
  return (
    <LookupBoundary fallback={notFound}>
      <NovelLookup novelSlug={novelSlug} notFound={notFound} />
    </LookupBoundary>
  );
};

export default NovelRedirect;
