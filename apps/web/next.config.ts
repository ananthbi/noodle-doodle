import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Self-contained server bundle for the (Platform-owned) Dockerfile: `node .next/standalone/server.js`.
  output: "standalone",
  poweredByHeader: false,
  reactStrictMode: true,
  productionBrowserSourceMaps: false,
};

export default nextConfig;
