import type { NextConfig } from "next";
import createNextIntlPlugin from "next-intl/plugin";

const withNextIntl = createNextIntlPlugin("./i18n/request.ts");

const allowedDevOrigins = [
  "127.0.0.1",
  "localhost",
  ...(process.env.NEXT_ALLOWED_DEV_ORIGINS?.split(",")
    .map((origin) => origin.trim())
    .filter(Boolean) ?? []),
];

const nextConfig: NextConfig = {
  output: "standalone",
  // Repody uses plain <img> elements (zero next/image usages); exclude sharp/@img (~37 MB) from standalone output.
  outputFileTracingExcludes: {
    "*": ["node_modules/@img/**", "node_modules/sharp/**"],
  },
  poweredByHeader: false,
  // Next 16 blocks cross-origin HMR when UI is opened as 127.0.0.1 vs localhost.
  allowedDevOrigins,
  compiler: {
    // Strip Sentry debug/tracing code paths cleanly without @sentry/nextjs build wrapper overhead.
    define: {
      __SENTRY_DEBUG__: "false",
      __SENTRY_TRACING__: "false",
    },
  },
  // Keep public health check and marketing site access-request URLs stable across the
  // Core-only BFF transition (both map cleanly to Core's public endpoints via /api/core/*).
  async rewrites() {
    return [
      { source: "/api/v1/healthz", destination: "/api/core/v1/healthz" },
      { source: "/api/v1/access-requests", destination: "/api/core/v1/access-requests" },
    ];
  },
  // Browser protections for every page: no framing (clickjacking on publish and delete), no
  // MIME sniffing, no full URLs (report ids) in the Referer sent to other sites.
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Frame-Options", value: "DENY" },
          // No framing, plugins, external form actions, or <base> tricks. Scripts, images and
          // styles are not restricted here: the brand logo is any URL set at runtime, and
          // model-written Markdown renders no images (document-markdown-preview.tsx).
          {
            key: "Content-Security-Policy",
            value: "frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'",
          },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
          // HTTPS only for a year, on every subdomain (the app is never served over HTTP).
          { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
        ],
      },
    ];
  },
};

export default withNextIntl(nextConfig);
