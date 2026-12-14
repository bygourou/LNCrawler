import { createBrowserRouter, Navigate } from 'react-router-dom';
import { Suspense } from 'react';
import App from './App';
import RouteSpinner from '@components/common/RouteSpinner';
import RouteError from '@components/common/RouteError';
import NotFoundRedirect from '@components/common/NotFoundRedirect';
import PageBoundary from '@components/common/PageBoundary';
import HomeSkeleton from '@components/home/HomeSkeleton';
import ReadingListsSkeleton from '@components/readinglist/ReadingListsSkeleton';
import ReadingListDetailSkeleton from '@components/readinglist/ReadingListDetailSkeleton';
import ChatSkeleton from '@components/chat/ChatSkeleton';
import SearchSkeleton from '@components/search/SearchSkeleton';
import ChapterListSkeleton from '@components/novels/ChapterListSkeleton';
import SourceDetailSkeleton from '@components/novels/sourceDetail/SourceDetailSkeleton';
import ImageGallerySkeleton from '@components/novels/ImageGallerySkeleton';
import {
    homeLoader,
    novelRedirectLoader,
    chatLoader,
    readingListsLoader,
    readingListDetailLoader,
    chapterListLoader,
    galleryLoader,
    searchLoader,
} from './router/loaders';
import {
    ChapterList,
    ChapterReader,
    ChatPage,
    DownloadForm,
    DownloadStatus,
    DownloaderHome,
    HomePage,
    ImageGallery,
    Layout,
    LibraryPage,
    LoginPage,
    NovelRedirect,
    NovelUpdatesImportPage,
    PublicProfilePage,
    ReadingHistoryPage,
    ReadingListDetail,
    ReadingListsPage,
    RegisterPage,
    ResetPasswordPage,
    RunningJobsPage,
    S,
    SearchPage,
    SearchResults,
    SettingsPage,
    SourceDetail,
} from './router/pages';

export const router = createBrowserRouter([
    {
        element: <App />,
        children: [
            {
                element: <Layout />,
                HydrateFallback: RouteSpinner,
                children: [
                    // Authentication routes
                    { path: '/login', element: S(LoginPage), errorElement: <RouteError /> },
                    { path: '/register', element: S(RegisterPage), errorElement: <RouteError /> },
                    { path: '/settings', element: S(SettingsPage) },
                    { path: '/u/:username', element: S(PublicProfilePage) },
                    { path: '/reset-password', element: S(ResetPasswordPage) },

                    // Library and History routes
                    { path: '/library', element: S(LibraryPage) },
                    { path: '/history', element: S(ReadingHistoryPage) },
                    // Loader routes prefetch their query without awaiting it (see
                    // router/loaders.ts): navigation commits instantly, and the page's
                    // useSuspenseQuery suspends to the skeleton until the request lands.
                    // The skeleton is also the cold-load HydrateFallback.
                    // Reading Lists routes
                    { path: '/reading-lists', element: <PageBoundary fallback={<ReadingListsSkeleton />}><ReadingListsPage /></PageBoundary>, loader: readingListsLoader, HydrateFallback: ReadingListsSkeleton, errorElement: <RouteError /> },
                    { path: '/reading-lists/:listId', element: <PageBoundary fallback={<ReadingListDetailSkeleton />}><ReadingListDetail /></PageBoundary>, loader: readingListDetailLoader, HydrateFallback: ReadingListDetailSkeleton, errorElement: <RouteError /> },

                    // Import route
                    { path: '/import', element: S(NovelUpdatesImportPage) },

                    // Chat route
                    { path: '/chat', element: <PageBoundary fallback={<ChatSkeleton />}><ChatPage /></PageBoundary>, loader: chatLoader, HydrateFallback: ChatSkeleton, errorElement: <RouteError /> },
                    // Legacy board URLs
                    { path: '/boards', element: <Navigate to="/chat" replace /> },
                    { path: '/boards/:boardSlug', element: <Navigate to="/chat" replace /> },

                    // Downloader routes
                    { path: '/download', element: S(DownloaderHome) },
                    { path: '/download/jobs', element: S(RunningJobsPage) },
                    { path: '/download/search/:jobId', element: S(SearchResults) },
                    { path: '/download/:jobId/:novelIndex/:sourceIndex', element: S(DownloadForm) },
                    { path: '/download/status/:jobId', element: S(DownloadStatus) },

                    // Novel reading routes with new URL structure
                    { path: '/novels/search', element: <PageBoundary fallback={<SearchSkeleton />}><SearchPage /></PageBoundary>, loader: searchLoader, HydrateFallback: SearchSkeleton, errorElement: <RouteError /> },
                    { path: '/novels/:novelSlug', element: <PageBoundary fallback={<RouteSpinner />}><NovelRedirect /></PageBoundary>, loader: novelRedirectLoader, HydrateFallback: RouteSpinner, errorElement: <RouteError /> },
                    { path: '/novels/:novelSlug/:sourceSlug', element: <PageBoundary fallback={<SourceDetailSkeleton />}><SourceDetail /></PageBoundary> },
                    { path: '/novels/:novelSlug/:sourceSlug/chapterlist', element: <PageBoundary fallback={<ChapterListSkeleton />}><ChapterList /></PageBoundary>, loader: chapterListLoader, HydrateFallback: ChapterListSkeleton, errorElement: <RouteError /> },
                    // The reader keeps a plain Suspense: it stays mounted across chapter
                    // changes (it preloads the next chapter) instead of remounting. It restores
                    // its own reading position (useReaderScrollSaving), hence `ownScroll`.
                    { path: '/novels/:novelSlug/:sourceSlug/chapter/:chapterNumber', handle: { ownScroll: true, readerRoute: true }, element: <Suspense fallback={<RouteSpinner />}><ChapterReader /></Suspense> },
                    { path: '/novels/:novelSlug/:sourceSlug/gallery', element: <PageBoundary fallback={<ImageGallerySkeleton />}><ImageGallery /></PageBoundary>, loader: galleryLoader, HydrateFallback: ImageGallerySkeleton, errorElement: <RouteError /> },

                    // Home page: the loader returns an un-awaited promise so navigation
                    // commits instantly; the PageBoundary shows the skeleton until it
                    // resolves (HydrateFallback covers the cold-load initialize tick).
                    { path: '/', element: <PageBoundary fallback={<HomeSkeleton />}><HomePage /></PageBoundary>, loader: homeLoader, HydrateFallback: HomeSkeleton, errorElement: <RouteError /> },

                    // Fallback route - redirect to home
                    { path: '*', element: <NotFoundRedirect /> },
                ],
            },
        ],
    },
]);
