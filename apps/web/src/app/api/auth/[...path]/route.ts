import { NextRequest, NextResponse } from "next/server";

/**
 * Explicit proxy for /api/auth/* → backend.
 *
 * Why this exists: the generic Next.js rewrite at next.config.js
 * forwards most upstream headers, but Set-Cookie is sometimes lost
 * when the upstream is on a different origin (api:8000 vs the web
 * server's origin). For auth that's fatal — the cookie never reaches
 * the browser, every subsequent /me returns 401, and the user
 * appears to never be logged in.
 *
 * This route handler explicitly reads each Set-Cookie header from
 * the upstream response (using getSetCookie() which handles multiple
 * Set-Cookie values correctly) and re-attaches them on the
 * NextResponse. Same for the request side — we forward the user's
 * Cookie header to the upstream so /me can find their session.
 *
 * Route handlers take precedence over rewrites, so this file
 * intercepts every /api/auth/* request automatically. The catch-all
 * [...path] segment lets us cover signup/login/logout/me/etc with
 * one file.
 */

const INTERNAL_API_URL =
  process.env.INTERNAL_API_URL ||
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  "http://api:8000";

async function proxy(req: NextRequest, params: { path: string[] }) {
  const subpath = (params.path || []).join("/");
  const target = `${INTERNAL_API_URL}/api/auth/${subpath}${req.nextUrl.search}`;

  // Build the outgoing headers — copy everything except hop-by-hop
  // headers and the Host header (Node's fetch sets that itself).
  const outgoingHeaders = new Headers();
  for (const [key, value] of req.headers) {
    const k = key.toLowerCase();
    if (k === "host" || k === "connection" || k === "content-length") continue;
    outgoingHeaders.set(key, value);
  }

  // Forward the body for POST/PUT/PATCH; GETs/DELETEs have no body.
  const init: RequestInit = {
    method: req.method,
    headers: outgoingHeaders,
    redirect: "manual",
    // Required so streaming bodies work in newer Node — see
    // https://github.com/nodejs/node/issues/46221
    // @ts-expect-error - duplex isn't yet in lib types but Node accepts it
    duplex: "half",
  };
  if (req.method !== "GET" && req.method !== "HEAD") {
    init.body = req.body;
  }

  let upstream: Response;
  try {
    upstream = await fetch(target, init);
  } catch (err) {
    return new NextResponse(
      JSON.stringify({
        detail:
          err instanceof Error
            ? `Auth proxy: ${err.message}`
            : "Auth proxy: upstream unreachable",
      }),
      { status: 502, headers: { "content-type": "application/json" } },
    );
  }

  // Copy the upstream body verbatim. Reading as a buffer because
  // streaming the response body through to the NextResponse gets
  // complicated for the small auth payloads we deal with here.
  const buf = await upstream.arrayBuffer();

  // Clone every response header EXCEPT Set-Cookie (handled below
  // separately so multiple Set-Cookie values land properly).
  const respHeaders = new Headers();
  upstream.headers.forEach((value, key) => {
    if (key.toLowerCase() === "set-cookie") return;
    respHeaders.set(key, value);
  });

  const response = new NextResponse(buf, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: respHeaders,
  });

  // Set-Cookie forwarding. We try three approaches in priority order
  // because different Node / Next.js / undici versions expose
  // multiple Set-Cookie headers differently — and getting this wrong
  // is exactly the bug we're trying to fix (Set-Cookie reaches the
  // proxy but never the browser).
  //
  //   1. getSetCookie() — Node 18+ undici. Returns string[] with one
  //      entry per Set-Cookie header. Best path.
  //   2. raw() / Symbol.for(...) on Headers — older Node versions.
  //   3. headers.get("set-cookie") — fallback. Single combined
  //      string; works for one cookie, breaks for multiple.
  let setCookieList: string[] = [];
  const headersAny = upstream.headers as unknown as {
    getSetCookie?: () => string[];
    raw?: () => Record<string, string[]>;
  };
  if (typeof headersAny.getSetCookie === "function") {
    setCookieList = headersAny.getSetCookie();
  } else if (typeof headersAny.raw === "function") {
    const raw = headersAny.raw();
    setCookieList = raw["set-cookie"] || raw["Set-Cookie"] || [];
  }
  if (setCookieList.length === 0) {
    const single = upstream.headers.get("set-cookie");
    if (single) setCookieList = [single];
  }
  for (const cookieStr of setCookieList) {
    // Log loudly so we can see during dev whether cookies are
    // actually being forwarded.
    console.log("[auth-proxy] forwarding cookie:", cookieStr.slice(0, 60), "...");
    response.headers.append("set-cookie", cookieStr);
  }
  if (setCookieList.length === 0 && upstream.status >= 200 && upstream.status < 300) {
    console.warn(
      "[auth-proxy] upstream",
      target,
      "returned",
      upstream.status,
      "but no Set-Cookie header — sessions won't persist",
    );
  }

  return response;
}

export async function GET(req: NextRequest, ctx: { params: { path: string[] } }) {
  return proxy(req, ctx.params);
}
export async function POST(req: NextRequest, ctx: { params: { path: string[] } }) {
  return proxy(req, ctx.params);
}
export async function PUT(req: NextRequest, ctx: { params: { path: string[] } }) {
  return proxy(req, ctx.params);
}
export async function DELETE(req: NextRequest, ctx: { params: { path: string[] } }) {
  return proxy(req, ctx.params);
}
export async function PATCH(req: NextRequest, ctx: { params: { path: string[] } }) {
  return proxy(req, ctx.params);
}
