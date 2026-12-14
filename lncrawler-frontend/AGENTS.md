# lncrawler-frontend

React + TypeScript (Vite). Lint is oxlint (type-aware); `tsconfig` is strict.

- Commands: `npm run lint` (constants + i18n checks + oxlint), `npm run typecheck`, `npm test` (vitest).
- See a change in the browser: rebuild the container,
  `docker compose up -d --build --no-deps frontend` (the bare Vite server cannot reach the API).
- User-facing text: follow the `i18n-locales` skill (edit only `en.json` by hand).
- Server state through TanStack Query: generated hooks/queryOptions; loaders prefetch, components useSuspenseQuery; mutations invalidate keys; no fetch in useEffect.
- Shared constants come from the backend: `npm run constants:sync`, never edit
  `src/generated/` by hand.
- The API client is generated with Orval from `lncrawler-api/openapi.yaml` into
  `src/generated/api/` (`orval.config.ts`, mutator `src/services/orvalMutator.ts`).
  The commit hook regenerates both after an API change (re-stage them); by hand:
  `npm run api:sync`; check.sh `openapi` verifies. The build does not run Orval: the files are committed.
