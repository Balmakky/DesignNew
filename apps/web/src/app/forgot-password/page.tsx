"use client";

import { useState } from "react";
import Link from "next/link";
import { CheckCircle2, Loader2, Mail } from "lucide-react";
import { auth } from "@/src/lib/api";

/**
 * Forgot-password page. The user enters an email; we POST to
 * /auth/forgot-password and the backend (which always 204s to
 * prevent email enumeration) sends a reset email if the address is
 * registered. We always show the same "if the address is on file,
 * we sent you a reset link" success state regardless — preserving
 * the enumeration mitigation on the client too.
 */

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!email.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await auth.forgotPassword(email.trim());
      setSent(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-panel px-4 py-12">
      <div className="w-full max-w-md rounded-xl border border-line bg-surface p-8 shadow-soft">
        {sent ? (
          <div className="text-center">
            <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-good-soft text-good">
              <CheckCircle2 size={22} />
            </span>
            <h1 className="text-[20px] font-semibold tracking-tight text-ink">
              Check your email
            </h1>
            <p className="mt-2 text-[13.5px] text-subtle">
              If an account with that email exists, we&rsquo;ve sent a link to
              reset your password. The link expires in 1 hour.
            </p>
            <p className="mt-4 text-[12px] text-subtle">
              Didn&rsquo;t get it? Check your spam folder, or try again with a
              different email.
            </p>
            <Link
              href="/login"
              className="focus-ring mt-5 inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-4 py-2 text-[13px] font-semibold text-ink hover:border-secondary hover:text-secondary"
            >
              Back to sign in
            </Link>
          </div>
        ) : (
          <>
            <h1 className="text-[20px] font-semibold tracking-tight text-ink">
              Reset your password
            </h1>
            <p className="mt-2 text-[13.5px] text-subtle">
              Enter the email on your account. We&rsquo;ll send you a link to
              choose a new password.
            </p>
            <form onSubmit={submit} className="mt-5 space-y-3">
              <label className="block">
                <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-subtle">
                  Email
                </span>
                <input
                  type="email"
                  required
                  autoFocus
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@example.com"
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
                disabled={busy || !email.trim()}
                className="focus-ring inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[13px] font-semibold text-white shadow-soft hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {busy ? (
                  <Loader2 size={14} className="animate-spin" />
                ) : (
                  <Mail size={14} />
                )}
                Send reset link
              </button>
            </form>
            <p className="mt-5 text-center text-[12.5px] text-subtle">
              Remembered your password?{" "}
              <Link href="/login" className="text-secondary hover:underline">
                Sign in
              </Link>
            </p>
          </>
        )}
      </div>
    </main>
  );
}
