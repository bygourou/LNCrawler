import { keepPreviousData } from '@tanstack/react-query';
import { useNovelsAutocompleteList } from '../generated/api/endpoints/novels/novels';

export interface AutocompleteOption {
  name: string;
  count: number;
}

// Suggestions for a tag or author input. Pass a debounced value so each keystroke
// does not hit the endpoint. An empty input clears the list. The previous suggestions
// stay on screen until the next answer, so typing does not flicker.
export function useAutocomplete(kind: 'tag' | 'author', input: string) {
  const enabled = input.length >= 1;
  const query = useNovelsAutocompleteList(
    { type: kind, query: input, limit: 10 },
    {
      query: {
        enabled,
        placeholderData: keepPreviousData,
        select: (response): AutocompleteOption[] => (enabled ? response.data : []),
      },
    },
  );

  return {
    options: enabled ? (query.data ?? []) : [],
    loading: enabled && query.isFetching,
  };
}
