"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { CheckCircle2, Loader2, Mail, XCircle } from "lucide-react";
import { auth } from "@/src/lib/api";

/**
 * Accept-invite landing. The invite email points here with ?token=…
 *
 * Two flows depending on whether the recipient already has an account
 * with that email:
 *   - New user → form for display_name + password, then we create
 *     account + accept invite + auto-sign-in.
 *   - Existing user → we still try the accept call without
 *     credentials; backend creates the Membership, signs them in.
 *
 * The token itself is what authorises everything — no separate sign-in
 * step needed.
 */

export default function AcceptInvitePage() {
  return (
    <Suspense fallback={null}>
      <AcceptInner />
    </Suspense>
  );
}

function AcceptInner() {
  const params = useSearchParams();
  const router = useRouter();
  const token = params?.get("token") ?? "";

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Try existing-user path first; if backend says we need credentials,
  // show the form. Skip the auto-attempt if no token.
  const [needsCredentials, setNeedsCredentials] = useState(!token);
  const [tried, setTried] = useState(false);
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");

  // First attempt — try to consume the invite without credentials. If
  // the backend tells us a new account is required, fall through to
  // the form.
  useEffect(() => {
    if (!token || tried) return;
    setTried(true);
    setBusy(true);
    auth
      .acceptInvite({ token })
      .then(() => router.push("/"))
      .catch((err) => {
        const msg = err instanceof Error ? err.message : "Invite failed.";
        if (/display_name|password/.test(msg)) {
          setNeedsCredentials(true);
        } else {
          setError(msg);
        }
      })
      .finally(() => setBusy(false));
  }, [token, tried, router]);

  if (!token) {
    return (
      <AuthShell>
        <div className="text-center">
          <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-risk-soft text-risk">
            <XCircle size={22} />
          </span>
          <h1 className="text-[20px] font-semibold tracking-tight text-ink">
            Invite link is missing its token
          </h1>
          <p className="mt-2 text-[13.5px] text-subtle">
            Open the latest invite email and click the link there. If the link
            looks broken, ask the person who invited you to resend.
          </p>
        </div>
      </AuthShell>
    );
  }

  if (error) {
    return (
      <AuthShell>
        <div className="text-center">
          <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-risk-soft text-risk">
            <XCircle size={22} />
          </span>
          <h1 className="text-[20px] font-semibold tracking-tight text-ink">
            Couldn&rsquo;t accept invite
          </h1>
          <p className="mt-2 text-[13.5px] text-subtle">{error}</p>
          <p className="mt-4 text-[12px] text-subtle">
            Most invite issues come from expired links. Ask the person who
            invited you to send a fresh one.
          </p>
          <Link
            href="/login"
            className="focus-ring mt-5 inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-4 py-2 text-[13px] font-semibold text-ink hover:border-secondary hover:text-secondary"
          >
            Go to sign in
          </Link>
        </div>
      </AuthShell>
    );
  }

  if (!needsCredentials) {
    return (
      <AuthShell>
        <div className="text-center">
          <Loader2
            size={20}
            className="mx-auto animate-spin text-secondary"
          />
          <p className="mt-2 text-[13px] text-subtle">Accepting your invite…</p>
        </div>
      </AuthShell>
    );
  }

  // New-account form.
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (password.length < 10) {
      setError("Password must be at least 10 characters.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await auth.acceptInvite({
        token,
        display_name: displayName.trim(),
        password,
      });
      router.push("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't accept invite.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell>
      <div className="text-center">
        <span className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-secondary-soft text-secondary">
          <CheckCircle2 size={22} />
        </span>
        <h1 className="text-[20px] font-semibold tracking-tight text-ink">
          Finish setting up your account
        </h1>
        <p className="mt-2 text-[13.5px] text-subtle">
          Pick a name and password and you&rsquo;re in.
        </p>
      </div>
      <form onSubmit={submit} className="mt-5 space-y-3">
        <label className="block">
          <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-subtle">
            Your name
          </span>
          <input
            required
            autoFocus
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            placeholder="Maya Rodriguez"
            className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
          />
        </label>
        <label className="block">
          <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-subtle">
            Password
          </span>
          <input
            type="password"
            required
            minLength={10}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
          />
          <span className="mt-1 block text-[11px] text-subtle">
            At least 10 characters.
          </span>
        </label>
        {error ? (
          <div className="rounded-md border border-risk/30 bg-risk-soft px-3 py-2 text-[12.5px] text-risk">
            {error}
          </div>
        ) : null}
        <button
          type="submit"
          disabled={busy || !displayName.trim() || password.length < 10}
          className="focus-ring inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[13px] font-semibold text-white shadow-soft hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy ? (
            <Loader2 size={14} className="animate-spin" />
          ) : (
            <Mail size={14} />
          )}
          Accept invite & sign in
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
