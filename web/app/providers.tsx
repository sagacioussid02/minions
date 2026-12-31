"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";

/**
 * Client-side root. Wraps every page in a TanStack Query client that polls
 * twice a minute by default. Every poll reads from the database, which bills
 * by the bytes it sends, so a query that needs to be fresher has to say so.
 */
export function Providers({ children }: { children: React.ReactNode }) {
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            // Initial load is RSC; this only takes over after hydration.
            staleTime: 10_000,
            refetchInterval: 30_000,
            refetchOnWindowFocus: false,
          },
        },
      }),
  );
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
