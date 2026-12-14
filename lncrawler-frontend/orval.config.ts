import { defineConfig } from 'orval';

// Typed client for the backend API, generated from the committed schema
// (lncrawler-api/openapi.yaml, written by `npm run api:sync`). Requests go
// through services/orvalMutator.ts, which delegates to services/api.ts so
// CSRF, auth, error reporting and the error contract are the same as the
// hand-written services.
//
// ORVAL_INPUT / ORVAL_OUT are only set by scripts/api.mjs check, which
// regenerates into a temporary tree and diffs it against the committed one.
// The temporary output sits at the same depth under src/, so the relative
// mutator import is identical.
const OUT = process.env.ORVAL_OUT ?? 'src/generated/api';

export default defineConfig({
  lncrawler: {
    input: {
      target: process.env.ORVAL_INPUT ?? '../lncrawler-api/openapi.yaml',
    },
    output: {
      mode: 'tags-split',
      target: `${OUT}/endpoints`,
      schemas: `${OUT}/model`,
      // React Query hooks next to the plain functions. httpClient keeps the
      // requests on the fetch runtime (and so on orvalMutator).
      client: 'react-query',
      httpClient: 'fetch',
      clean: true,
      urlEncodeParameters: true,
      override: {
        fetch: {
          runtimeImplementationStyle: 'shared',
        },
        mutator: {
          name: 'orvalMutator',
          path: 'src/services/orvalMutator.ts',
        },
        query: {
          // Hooks return the whole {data, status, ...} envelope, like the plain functions.
          // GET -> query hooks, other verbs -> mutation hooks (Orval's default; a global
          // useQuery/useMutation would force every operation to one kind).
          useSuspenseQuery: true,
          // Infinite hooks only for operations that take a `page` query param.
          useInfinite: true,
          useInfiniteQueryParam: 'page',
          shouldExportKeys: true,
        },
      },
    },
  },
});
