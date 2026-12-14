// The page number in a paginated envelope's `next` link, or undefined when there is no next page
export function nextPageOf(next: string | null | undefined): number | undefined {
  if (!next) return undefined;
  const page = Number(new URL(next, 'http://localhost').searchParams.get('page'));
  return Number.isInteger(page) && page > 0 ? page : undefined;
}
