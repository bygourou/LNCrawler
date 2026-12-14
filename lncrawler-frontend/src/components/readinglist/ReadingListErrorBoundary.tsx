import { Component, type ReactNode } from 'react';
import { reportError } from '@services/errorReporter';

interface Props {
  // Shown in place of the children when a query they suspend on fails.
  fallback: ReactNode;
  children: ReactNode;
}

interface State {
  failed: boolean;
}

/**
 * Turns a failed Suspense query into the page's own fallback, so a missing list or a failed
 * page keeps its message instead of sending the whole route to the error page.
 * Remount it (change its key) to retry.
 */
class ReadingListErrorBoundary extends Component<Props, State> {
  state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  componentDidCatch(error: unknown) {
    reportError(error, { context: 'reading-list query' });
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

export default ReadingListErrorBoundary;
