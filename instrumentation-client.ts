import { initBrowserErrorReporting } from "@/lib/report-error";

// Errors only: Bugsink keeps no traces, so no navigation spans (onRouterTransitionStart).
initBrowserErrorReporting();
