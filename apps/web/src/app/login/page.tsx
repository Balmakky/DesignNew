"use client";

import { FormEvent, Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Loader2, LogIn } from "lucide-react";
import { auth, ApiError } from "@/src/lib/api";
import { setCurrentUser } from "@/src/components/AuthGate";

/**
 * Login page — email + password only. Self-signup is at /signup.
 *
 * After a successful login we route to ?next=… (the path the user
 * tried to visit before the redirect) or fall back to / (home).
 *
 * Wrapped in <Suspense> because useSearchParams() is a client hook
 * that opts the page out of static prerendering — without the
 * boundary, `next build` errors on this page during the static-export
 * pass.
 */
export default function LoginPage() {
  return (
    <Suspense fallback={null}>
      <LoginForm />
    </Suspense>
  );
}

function LoginForm() {
  const router = useRouter();
  const search = useSearchParams();
  const next = search?.get("next") || "/";

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const me = await auth.login({ email, password });
      setCurrentUser(me);
      router.replace(next);
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.detail
          : err instanceof Error
            ? err.message
            : "Login failed";
      setError(message);
      setSubmitting(false);
    }
  }

  return (
    <div className="flex min-h-[calc(100vh-64px)] items-center justify-center bg-bg px-4">
      <div className="w-full max-w-sm rounded-xl border border-hairline bg-surface p-8 shadow-soft animate-fade-in-up">
        <div className="mb-6 text-center">
          <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-secondary">
            WhiteHelmet AI
          </div>
          <h1 className="mt-1 text-[20px] font-semibold text-ink">
            Sign in to your account
          </h1>
          <p className="mt-1 text-[12.5px] text-subtle">
            Welcome back. Enter your work email and password.
          </p>
        </div>

        {error ? (
          <div className="mb-4 rounded-md border border-risk/30 bg-risk-soft px-3 py-2 text-[12.5px] text-risk">
            {error}
          </div>
        ) : null}

        <form onSubmit={onSubmit} className="flex flex-col gap-3">
          <label className="flex flex-col gap-1 text-[12.5px] text-subtle">
            Email
            <input
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="focus-ring rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] text-ink"
              placeholder="you@firm.com"
            />
          </label>
          <label className="flex flex-col gap-1 text-[12.5px] text-subtle">
            Password
            <input
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="focus-ring rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] text-ink"
            />
          </label>
          <button
            type="submit"
            disabled={submitting || !email || !password}
            className="focus-ring mt-2 inline-flex items-center justify-center gap-2 rounded-md bg-secondary px-4 py-2.5 text-[13.5px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {submitting ? (
              <Loader2 size={14} className="animate-spin" />
            ) : (
              <LogIn size={14} />
            )}
            Sign in
          </button>
        </form>

        <div className="mt-6 text-center text-[12.5px] text-subtle">
          New here?{" "}
          <Link
            href="/signup"
            className="font-semibold text-secondary hover:underline"
          >
            Create an account
          </Link>
        </div>
      </div>
    </div>
  );
}
