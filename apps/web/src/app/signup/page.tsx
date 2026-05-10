"use client";

import { FormEvent, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Loader2, Sparkles } from "lucide-react";
import { auth, ApiError } from "@/src/lib/api";
import { setCurrentUser } from "@/src/components/AuthGate";

/**
 * Self-signup. Each new account gets its own organization.
 *
 * Beta UX intentionally minimal — name, work email, optional org name,
 * password. Phone + work-org-formal-name fields will land later when
 * we add the request-access gating.
 */
export default function SignupPage() {
  const router = useRouter();

  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [organizationName, setOrganizationName] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const me = await auth.signup({
        email,
        password,
        display_name: displayName,
        organization_name: organizationName,
      });
      setCurrentUser(me);
      router.replace("/");
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.detail
          : err instanceof Error
            ? err.message
            : "Signup failed";
      setError(message);
      setSubmitting(false);
    }
  }

  const passwordTooShort = password.length > 0 && password.length < 10;

  return (
    <div className="flex min-h-[calc(100vh-64px)] items-center justify-center bg-bg px-4 py-8">
      <div className="w-full max-w-md rounded-xl border border-hairline bg-surface p-8 shadow-soft animate-fade-in-up">
        <div className="mb-6 text-center">
          <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-secondary">
            WhiteHelmet AI
          </div>
          <h1 className="mt-1 text-[20px] font-semibold text-ink">
            Create your account
          </h1>
          <p className="mt-1 text-[12.5px] text-subtle">
            We&rsquo;ll spin up your private workspace and you can start
            running design reviews right away.
          </p>
        </div>

        {error ? (
          <div className="mb-4 rounded-md border border-risk/30 bg-risk-soft px-3 py-2 text-[12.5px] text-risk">
            {error}
          </div>
        ) : null}

        <form onSubmit={onSubmit} className="flex flex-col gap-3">
          <label className="flex flex-col gap-1 text-[12.5px] text-subtle">
            Your name
            <input
              type="text"
              autoComplete="name"
              required
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              className="focus-ring rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] text-ink"
              placeholder="Badr Almakky"
            />
          </label>
          <label className="flex flex-col gap-1 text-[12.5px] text-subtle">
            Work email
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
            Organization{" "}
            <span className="text-[11px] text-muted">(optional)</span>
            <input
              type="text"
              autoComplete="organization"
              value={organizationName}
              onChange={(e) => setOrganizationName(e.target.value)}
              className="focus-ring rounded-md border border-line bg-surface px-3 py-2 text-[13.5px] text-ink"
              placeholder="Your firm or team"
            />
          </label>
          <label className="flex flex-col gap-1 text-[12.5px] text-subtle">
            Password
            <input
              type="password"
              autoComplete="new-password"
              required
              minLength={10}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className={`focus-ring rounded-md border bg-surface px-3 py-2 text-[13.5px] text-ink ${
                passwordTooShort ? "border-caution" : "border-line"
              }`}
            />
            <span
              className={`text-[11px] ${
                passwordTooShort ? "text-caution" : "text-muted"
              }`}
            >
              At least 10 characters.
            </span>
          </label>
          <button
            type="submit"
            disabled={
              submitting ||
              !email ||
              password.length < 10 ||
              !displayName.trim()
            }
            className="focus-ring mt-2 inline-flex items-center justify-center gap-2 rounded-md bg-secondary px-4 py-2.5 text-[13.5px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {submitting ? (
              <Loader2 size={14} className="animate-spin" />
            ) : (
              <Sparkles size={14} />
            )}
            Create account
          </button>
        </form>

        <div className="mt-6 text-center text-[12.5px] text-subtle">
          Already have an account?{" "}
          <Link
            href="/login"
            className="font-semibold text-secondary hover:underline"
          >
            Sign in
          </Link>
        </div>
      </div>
    </div>
  );
}
