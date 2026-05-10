"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";
import { auth, type CurrentUser } from "@/src/lib/api";

/**
 * Auth gate + context provider.
 *
 * Renders nothing until we know whether the visitor is authed. Once we
 * know:
 *   - Authed user on any page → render children, expose user via the
 *     useCurrentUser() hook.
 *   - Unauthed visitor on a protected route → redirect to /login.
 *   - Anyone (authed or not) on /login or /signup → render children
 *     unconditionally so they can finish the auth flow.
 *
 * The /me check is best-effort: if the API returns 401 we treat that
 * as "unauthed and that's fine"; any other error surfaces as a banner
 * (e.g. backend down).
 */

const PUBLIC_ROUTES = new Set(["/login", "/signup"]);

let currentUserCache: CurrentUser | null = null;
const subscribers = new Set<(u: CurrentUser | null) => void>();

function setCurrentUserCache(u: CurrentUser | null) {
  currentUserCache = u;
  for (const fn of subscribers) fn(u);
}

export function useCurrentUser(): CurrentUser | null {
  const [user, setUser] = useState<CurrentUser | null>(currentUserCache);
  useEffect(() => {
    subscribers.add(setUser);
    return () => {
      subscribers.delete(setUser);
    };
  }, []);
  return user;
}

export function AuthGate({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() ?? "";
  const router = useRouter();
  const [state, setState] = useState<"loading" | "ready" | "redirecting">(
    "loading",
  );
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    // Use meSoft so 401 / 503 return null rather than throw — those
    // are normal "not signed in yet" / "real auth not enabled" states,
    // not errors. This stops Next.js's dev-mode error overlay from
    // surfacing the expected unauthed case as a runtime crash.
    auth
      .meSoft()
      .then((u) => {
        if (cancelled) return;
        if (u) {
          setCurrentUserCache(u);
          setState("ready");
          return;
        }
        // Unauthed. If they're on a public route (/login, /signup) let
        // them through so they can finish the auth flow. Otherwise
        // bounce to /login with a ?next= so post-auth we can route
        // them back to where they were going.
        setCurrentUserCache(null);
        if (PUBLIC_ROUTES.has(pathname)) {
          setState("ready");
        } else {
          const next = encodeURIComponent(pathname || "/");
          setState("redirecting");
          router.replace(`/login?next=${next}`);
        }
      })
      .catch((err) => {
        if (cancelled) return;
        // Anything that gets here is a real problem (backend
        // unreachable, CORS misconfig, etc.) — surface it.
        setError(err instanceof Error ? err.message : "Auth check failed");
        setState("ready");
      });
    return () => {
      cancelled = true;
    };
  }, [pathname, router]);

  if (state === "loading" || state === "redirecting") {
    return (
      <div className="flex min-h-[200px] items-center justify-center text-subtle">
        <Loader2 size={16} className="animate-spin" />
      </div>
    );
  }
  if (error) {
    return (
      <div className="mx-auto max-w-xl px-6 py-12 text-[13px] text-risk">
        <strong className="block mb-1">Authentication error</strong>
        {error}
      </div>
    );
  }
  return <>{children}</>;
}

/**
 * Imperative helpers used by login/signup pages — they update the
 * shared cache so the rest of the app (TopNav profile menu, etc.)
 * picks up the new identity without a hard reload.
 */
export function setCurrentUser(u: CurrentUser | null) {
  setCurrentUserCache(u);
}
