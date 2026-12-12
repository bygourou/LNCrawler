import { Outlet } from 'react-router-dom';
import { lazy } from 'react';
import RouteSpinner from '@components/common/RouteSpinner';
import PageBoundary from '@components/common/PageBoundary';

// Route-level code splitting: each page (and everything it alone imports, e.g.
// the reader or mdxeditor) is fetched on navigation instead of on first paint.
export const DownloaderHome = lazy(() => import('@components/downloader/DownloaderHome'));
export const SearchResults = lazy(() => import('@components/downloader/SearchResults'));
export const DownloadForm = lazy(() => import('@components/downloader/DownloadForm'));
export const DownloadStatus = lazy(() => import('@components/downloader/DownloadStatus'));
export const RunningJobsPage = lazy(() => import('@components/downloader/RunningJobsPage'));
export const NovelRedirect = lazy(() => import('@components/novels/NovelRedirect'));
export const SourceDetail = lazy(() => import('@components/novels/SourceDetail'));
export const ChapterList = lazy(() => import('@components/novels/ChapterList'));
export const ChapterReader = lazy(() => import('@components/reader/ChapterReader'));
export const SearchPage = lazy(() => import('@components/search/SearchPage'));
export const HomePage = lazy(() => import('@components/home/HomePage'));
export const LoginPage = lazy(() => import('@components/auth/LoginPage'));
export const RegisterPage = lazy(() => import('@components/auth/RegisterPage'));
export const SettingsPage = lazy(() => import('@components/auth/SettingsPage'));
export const PublicProfilePage = lazy(() => import('@components/profile/PublicProfilePage'));
export const ResetPasswordPage = lazy(() => import('@components/auth/ResetPasswordPage'));
export const LibraryPage = lazy(() => import('@components/library/LibraryPage'));
export const ReadingHistoryPage = lazy(() => import('@components/history/ReadingHistoryPage'));
export const ImageGallery = lazy(() => import('@components/novels/ImageGallery'));
export const ChatPage = lazy(() => import('@components/chat/ChatPage'));
export const ReadingListsPage = lazy(() => import('@components/readinglist/ReadingListsPage'));
export const ReadingListDetail = lazy(() => import('@components/readinglist/ReadingListDetail'));
export const NovelUpdatesImportPage = lazy(() => import('@components/import/NovelUpdatesImportPage'));

// Pathless layout: keeps App's chrome (Header/Footer) while the deepest matched
// route's loader is still pending, swapping only the Outlet for the fallback.
export const Layout = () => <Outlet />;

// Each page gets its own PageBoundary (keyed by pathname) so the fallback shows
// the instant navigation commits, instead of the previous page staying on screen
// until the lazy chunk or the data arrives. Pages with a loader pass their skeleton.
export const S = (Page: React.LazyExoticComponent<React.ComponentType>) =>
    <PageBoundary fallback={<RouteSpinner />}><Page /></PageBoundary>;
