import { defineConfig } from "orval";

// The web app's Core client (ADR 016): functions, TanStack Query options and keys, generated from
// Core's OpenAPI document. Every call goes through `coreFetch`. https://orval.dev/docs/guides/react-query.md
export default defineConfig({
  core: {
    input: { target: "./lib/api/core-openapi.json" },
    output: {
      mode: "tags-split",
      target: "./lib/api/generated/core/core.ts",
      schemas: "./lib/api/generated/core/model",
      client: "react-query",
      httpClient: "fetch",
      clean: true,
      // Path parameters go through encodeURIComponent, so an id cannot change the route.
      urlEncodeParameters: true,
      override: {
        mutator: { path: "./lib/api/core-fetch.ts", name: "coreFetch" },
        fetch: { includeHttpResponseReturnType: false },
        query: { signal: true },
      },
    },
  },
});
