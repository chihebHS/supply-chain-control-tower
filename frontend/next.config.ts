import type { NextConfig } from "next";

const api = process.env.API_URL ?? "http://127.0.0.1:8040";

const config: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  devIndicators: false,
  async rewrites() {
    // Live stream is proxied by a route handler (src/app/api/stream) so it is never buffered.
    return [{ source: "/api/:path((?!stream$).*)", destination: `${api}/api/:path` }];
  },
};

export default config;
