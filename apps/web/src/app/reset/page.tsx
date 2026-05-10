"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Loader2, Save, XCircle } from "lucide-react";
import { auth } from "@/src/lib/api";

/**
 * Password reset landing page. The reset email links here with
 * ?token=… The user enters a new password, we POST to
 * /auth/reset-password, and on success the backend has already
 * minted a fresh session cookie — we redirect to /.
 *
 * Token validity is checked server-side; we surface "this link is
 * invalid or expired" as a polite error and route the user to
 * /forgot-password to request a new one.
 */

export default function ResetPage() {
  return (
    <Suspense fallback={null}>
      <ResetInner />
    </Suspense>
  );
}

function ResetInner() {
  const params = useSearchParams();
  const router = useRouter();
  const token = params?.get("token") ?? "";
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!token) {
    return (
      <AuthShell>
        <div className="text-center">
          <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-risk-soft text-risk">
            <XCircle size={22} />
          </span>
          <h1 className="text-[20px] font-semibold tracking-tight text-ink">
            Reset link is missing its token
          </h1>
          <p className="mt-2 text-[13.5px] text-subtle">
            Open the latest reset email and click the link there, or request a
            fresh one.
          </p>
          <Link
            href="/forgot-password"
            className="focus-ring mt-5 inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-4 py-2 text-[13px] font-semibold text-ink hover:border-secondary hover:text-secondary"
          >
            Request a new link
          </Link>
        </div>
      </AuthShell>
    );
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (password.length < 10) {
      setError("Use at least 10 characters.");
      return;
    }
    if (password !== confirm) {
      setError("The two passwords don't match.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await auth.resetPassword(token, password);
      // Backend has minted a fresh session — straight to home.
      router.push("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reset failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell>
      <h1 className="text-[20px] font-semibold tracking-tight text-ink">
        Choose a new password
      </h1>
      <p className="mt-2 text-[13.5px] text-subtle">
        Pick something at least 10 characters long. After saving you&rsquo;ll
        be signed in.
      </p>
      <form onSubmit={submit} className="mt-5 space-y-3">
        <label className="block">
          <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-subtle">
            New password
          </span>
          <input
            type="password"
            required
            autoFocus
            minLength={10}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
          />
        </label>
        <label className="block">
          <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-subtle">
            Confirm new password
          </span>
          <input
            type="password"
            required
            minLength={10}
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
          />
        </label>
        {error ? (
          <div className="rounded-md border border-risk/30 bg-risk-soft px-3 py-2 text-[12.5px] text-risk">
            {error}
          </div>
        ) : null}
        <button
          type="submit"
          disabled={busy || password.length < 10 || password !== confirm}
          className="focus-ring inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[13px] font-semibold text-white shadow-soft hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy ? (
            <Loader2 size={14} className="animate-spin" />
          ) : (
            <Save size={14} />
          )}
          Save and sign in
        </button>
      </form>
    </AuthShell>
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
