import { environmentManager, MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/api-error";
import { reportClientError } from "@/lib/report-error";

/** https://tanstack.com/query/latest/docs/framework/react/guides/advanced-ssr */
function makeQueryClient(): QueryClient {
  return new QueryClient({
    // Report unexpected client / 5xx server failures to Bugsink, ignoring expected 4xx user errors.
    // The caches' onError runs once per failure, after the retries (TanStack's global callbacks).
    queryCache: new QueryCache({
      onError: (error, query) => {
        if (environmentManager.isServer() || (error instanceof ApiError && error.status < 500))
          return;
        reportClientError(error, { query: query.queryKey });
      },
    }),
    mutationCache: new MutationCache({
      onError: (error, _variables, _context, mutation) => {
        if (error instanceof ApiError && error.status < 500) return;
        reportClientError(error, { mutation: mutation.options.mutationKey });
      },
    }),
    defaultOptions: {
      queries: {
        // With SSR, set a staleTime above 0 so the client does not refetch immediately.
        staleTime: 60 * 1000,
      },
    },
  });
}

let browserQueryClient: QueryClient | undefined;

/** A new client per server call (nothing shared between requests); one for the browser tab. */
export function getQueryClient(): QueryClient {
  if (environmentManager.isServer()) return makeQueryClient();
  browserQueryClient ??= makeQueryClient();
  return browserQueryClient;
}
