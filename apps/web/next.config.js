/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  output: "standalone",
  // Default Next.js proxy timeout is 10 seconds, which kills any
  // upload whose backend handler runs longer than that — and the
  // submission upload routinely runs Docling extraction (5-30s for
  // a typical design PDF, including first-call model warm-up). The
  // proxy aborts and the browser sees "Internal Server Error" while
  // the API quietly finishes its work seconds later. Raising this
  // to 5 minutes covers extraction even on big sets without giving
  // up on real network failures.
  experimental: {
    proxyTimeout: 5 * 60 * 1000,
  },
  /**
   * Proxy /api/* through Next.js to the API container.
   *
   * Why: the frontend used to call ${NEXT_PUBLIC_API_BASE_URL}/api/...
   * with the env baked in at build time as http://localhost:8000.
   * That works when the browser is on the same machine as Docker, but
   * breaks the moment you put a tunnel (Cloudflare, ngrok) in front of
   * the web container — "localhost" then means the user's laptop, not
   * the Docker host. With rewrites, the frontend uses relative URLs
   * (/api/...) and Next.js forwards the request server-side over the
   * Docker network to api:8000. One tunnel to port 3000 handles
   * everything.
   *
   * The destination falls back to the NEXT_PUBLIC_API_BASE_URL env if
   * it's set (host-network dev) — otherwise the in-cluster service name
   * "api:8000".
   */
  async rewrites() {
    const internalApi =
      process.env.INTERNAL_API_URL ||
      process.env.NEXT_PUBLIC_API_BASE_URL ||
      "http://api:8000";
    return [
      {
        source: "/api/:path*",
        destination: `${internalApi}/api/:path*`,
      },
    ];
  },
};

module.exports = nextConfig;

