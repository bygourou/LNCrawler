import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import { useGetNovelDetailSuspense } from '../../generated/api/endpoints/novels/novels';
import NovelRedirect from './NovelRedirect';

vi.mock('../../generated/api/endpoints/novels/novels', () => ({ useGetNovelDetailSuspense: vi.fn() }));
vi.mock('@context/NotificationContext', () => ({ useNotification: () => ({ notify: vi.fn() }) }));

// RTL's automatic cleanup only runs with vitest globals, which this repo does not enable
afterEach(cleanup);

// The api.ts error contract: a failed request carries its status on error.response.
const apiError = (status: number) => Object.assign(new Error(`HTTP ${status}`), { response: { status } });

const renderAt = () => {
  const router = createMemoryRouter(
    [
      { path: '/', element: <div>home</div> },
      { path: '/novels/:novelSlug', element: <NovelRedirect />, errorElement: <div>route error</div> },
    ],
    { initialEntries: ['/novels/rising'] },
  );
  return render(<RouterProvider router={router} />);
};

describe('NovelRedirect lookup errors', () => {
  it('sends a missing novel (404) home', async () => {
    vi.mocked(useGetNovelDetailSuspense).mockImplementation(() => {
      throw apiError(404);
    });
    renderAt();
    expect(await screen.findByText('home')).toBeTruthy();
  });

  it('rethrows any other failure to the route error element', async () => {
    vi.mocked(useGetNovelDetailSuspense).mockImplementation(() => {
      throw apiError(500);
    });
    renderAt();
    expect(await screen.findByText('route error')).toBeTruthy();
    expect(screen.queryByText('home')).toBeNull();
  });
});
