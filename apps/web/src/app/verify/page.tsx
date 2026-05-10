"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { auth } from "@/src/lib/api";

/**
 * Email verification landing page. The verify-email link in the
 * outbound email points here with ?token=… The client POSTs the
 * token to /auth/verify-email and renders one of three states:
 * loading / verified / failed.
 *
 * Gracefully handles missing or expired tokens — both render as a
 * polite "this link no longer works, request a new one" rather than
 * a stack trace. Re-clicking a verified link is a 204 from the
 * backend so the success state always shows for already-verified
 * users.
 */

export default function VerifyPage() {
  return (
    <Suspense fallback={<VerifyLoading />}>
      <VerifyInner />
    </Suspense>
  );
}

function VerifyInner() {
  const params = useSearchParams();
  const token = params?.get("token") ?? "";
  const [state, setState] = useState<"loading" | "ok" | "error">("loading");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!token) {
      setState("error");
      setError("This verification link is missing its token.");
      return;
    }
    let cancelled = false;
    auth
      .verifyEmail(token)
      .then(() => !cancelled && setState("ok"))
      .catch((err) => {
        if (cancelled) return;
        setState("error");
        setError(err instanceof Error ? err.message : "Verification failed.");
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  return (
    <AuthShell>
      {state === "loading" ? <VerifyLoading /> : null}
      {state === "ok" ? (
        <div className="text-center">
          <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-good-soft text-good">
            <CheckCircle2 size={22} />
          </span>
          <h1 className="text-[20px] font-semibold tracking-tight text-ink">
            Email verified
          </h1>
          <p className="mt-2 text-[13.5px] text-subtle">
            Your account is fully set up. You can close this tab or jump back
            in.
          </p>
          <Link
            href="/"
            className="focus-ring mt-5 inline-flex items-center gap-1.5 rounded-md bg-secondary px-4 py-2 text-[13px] font-semibold text-white hover:bg-secondary/90"
          >
            Go to your projects
          </Link>
        </div>
      ) : null}
      {state === "error" ? (
        <div className="text-center">
          <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-risk-soft text-risk">
            <XCircle size={22} />
          </span>
          <h1 className="text-[20px] font-semibold tracking-tight text-ink">
            Couldn&rsquo;t verify your email
          </h1>
          <p className="mt-2 text-[13.5px] text-subtle">
            {error || "This link is invalid or has expired."}
          </p>
          <p className="mt-4 text-[12px] text-subtle">
            Sign in and request a fresh verification email from your account
            settings.
          </p>
          <Link
            href="/login"
            className="focus-ring mt-5 inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-4 py-2 text-[13px] font-semibold text-ink hover:border-secondary hover:text-secondary"
          >
            Go to sign in
          </Link>
        </div>
      ) : null}
    </AuthShell>
  );
}

function VerifyLoading() {
  return (
    <div className="text-center">
      <Loader2
        size={20}
        className="mx-auto animate-spin text-secondary"
      />
      <p className="mt-2 text-[13px] text-subtle">Verifying your email…</p>
    </div>
  );
}

function AuthShell({ children }: { children: React.ReactNode }) {
  return (
    <main className="flex min-h-screen items-center justify-center bg-panel px-4 py-12">
      <div className="w-full max-w-md rounded-xl border border-line bg-surface p-8 shadow-soft">
        {children}
      </div>
    </main>
  );
}
