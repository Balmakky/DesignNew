import Link from "next/link";
import { ArrowLeft, Compass } from "lucide-react";

/**
 * WhiteHelmet-branded 404.
 *
 * Replaces Next.js's default `404 | This page could not be found.` page.
 * Keeps the top chrome (TopNav renders from layout.tsx) and gives the
 * user two clear ways out: Home and Projects.
 *
 * Used whenever a user lands on an unknown URL — including typos and
 * cases where a page hasn't been built yet.
 */
export default function NotFound() {
  return (
    <div className="mx-auto flex min-h-[calc(100vh-4rem)] max-w-[1600px] items-center justify-center px-6 py-16">
      <div className="flex w-full max-w-xl flex-col items-center text-center">
        <div
          className="mb-6 grid h-14 w-14 place-items-center rounded-full bg-secondary-soft text-secondary"
          aria-hidden
        >
          <Compass size={24} />
        </div>

        <div className="mb-2 text-[11px] font-semibold uppercase tracking-[0.14em] text-secondary">
          404 · page not found
        </div>

        <h1 className="mb-3 text-[32px] font-bold leading-tight tracking-tight text-ink">
          We can&rsquo;t find that page.
        </h1>

        <p className="mb-8 max-w-md text-[15px] leading-relaxed text-subtle">
          The link may be stale, the submission may have moved, or the page
          might not exist yet. Head back to your projects and we&rsquo;ll
          pick up from there.
        </p>

        <div className="flex flex-wrap items-center justify-center gap-2">
          <Link
            href="/"
            className="focus-ring inline-flex items-center gap-1.5 rounded bg-brand px-4 py-2 text-[14px] font-medium text-white transition-colors hover:bg-brand-700"
          >
            <ArrowLeft size={15} />
            Back to Home
          </Link>
          <Link
            href="/projects"
            className="focus-ring inline-flex items-center gap-1.5 rounded border border-line bg-surface px-4 py-2 text-[14px] font-medium text-ink transition-colors hover:border-brand hover:text-brand"
          >
            Open Projects
          </Link>
        </div>
      </div>
    </div>
  );
}
