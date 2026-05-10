"use client";

import Link from "next/link";
import Image from "next/image";
import { usePathname } from "next/navigation";
import type { LucideIcon } from "lucide-react";
import {
  Compass,
  FileCheck2,
  HelpCircle,
  Home,
  LayoutDashboard,
  Library,
  Settings as SettingsIcon,
  Shield,
  Sparkles,
  User,
} from "lucide-react";
import { useAssistant } from "@/src/components/GlobalAssistant";

/**
 * WhiteHelmet AI Design Analysis — top chrome.
 *
 * A 64px black bar spanning the full viewport width. Layout:
 *
 *   [ logo ] [ product name ] …spacer… [ nav items ] [ help ] [ AI ] [ avatar ]
 *
 * Nav items are: Home · Projects · Knowledge Hub · Admin.
 * Active tab is indicated with a bold white label + 2px underline.
 *
 * The file is still called `SidebarNav.tsx` (and exports `SidebarNav` as
 * an alias) so existing imports keep working while the rest of the app
 * is migrated to the horizontal shell.
 */

const LOGO_URL =
  "https://core.whitehelmet.sa/obs/data_prod/org_38/logo_mark/017dc6d4-223d-4bfa-83f3-1d4f55aaad2e.jpg";

type NavItem = { href: string; label: string; icon: LucideIcon };

// Note: Assistant lives in the right-cluster sparkles button now (slides
// in as a side panel via GlobalAssistant). Don't duplicate it as a nav
// item — one entry point, fewer redundant surfaces.
const NAV_ITEMS: NavItem[] = [
  { href: "/", label: "Home", icon: Home },
  { href: "/projects", label: "Projects", icon: LayoutDashboard },
  { href: "/kb", label: "Knowledge Hub", icon: Library },
  { href: "/settings", label: "Admin Center", icon: SettingsIcon },
];

export function TopNav() {
  const pathname = usePathname() ?? "/";
  const assistant = useAssistant();

  function isActive(href: string): boolean {
    if (href === "/") return pathname === "/";
    return pathname === href || pathname.startsWith(href + "/");
  }

  return (
    <header className="sticky top-0 z-30 h-16 w-full border-b border-header-line bg-header-bg text-header-ink">
      <div className="mx-auto flex h-full max-w-[1600px] items-center gap-6 px-6">
        {/* Brand */}
        <Link href="/" className="flex shrink-0 items-center gap-3">
          <span
            className="grid h-10 w-10 place-items-center overflow-hidden rounded-full bg-white/5 ring-1 ring-white/10"
            aria-hidden
          >
            {/* We use plain <img> (not next/image) to avoid the remote
                domain config dance — the logo is a single tiny asset. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={LOGO_URL}
              alt="WhiteHelmet"
              width={40}
              height={40}
              className="h-10 w-10 object-cover"
            />
          </span>
          <span className="hidden text-[15px] font-semibold tracking-tight text-white sm:block">
            WhiteHelmet AI Design Analysis
          </span>
        </Link>

        {/* Primary nav */}
        <nav className="ml-4 hidden flex-1 items-center gap-1 md:flex">
          {NAV_ITEMS.map((item) => {
            const active = isActive(item.href);
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`relative inline-flex items-center gap-2 rounded px-3 py-2 text-[14px] font-medium transition-colors ${
                  active
                    ? "text-white"
                    : "text-header-subtle hover:text-white"
                }`}
              >
                <item.icon size={15} />
                <span>{item.label}</span>
                {active ? (
                  <span className="absolute inset-x-3 -bottom-[13px] h-[2px] rounded-full bg-white" />
                ) : null}
              </Link>
            );
          })}
        </nav>

        {/* Right cluster */}
        <div className="ml-auto flex items-center gap-1.5">
          <Link
            href="/help"
            title="Help & quick start"
            className="grid h-9 w-9 place-items-center rounded-full text-header-subtle transition-colors hover:bg-white/5 hover:text-white"
          >
            <HelpCircle size={18} />
          </Link>
          <button
            type="button"
            title="AI assistant (toggle side panel)"
            onClick={assistant.toggle}
            aria-pressed={assistant.isOpen}
            className={`focus-ring grid h-9 w-9 place-items-center rounded-full text-white transition-colors ${
              assistant.isOpen
                ? "bg-secondary-600 ring-2 ring-white/40"
                : "bg-secondary hover:bg-secondary-600"
            }`}
          >
            <Sparkles size={18} />
          </button>
          <button
            type="button"
            title="Account"
            className="ml-1 grid h-9 w-9 place-items-center rounded-full bg-white/5 text-white ring-1 ring-white/10 transition-colors hover:bg-white/10"
          >
            <User size={17} />
          </button>
        </div>
      </div>
    </header>
  );
}

// Back-compat alias — older code still imports SidebarNav.
export const SidebarNav = TopNav;

// ---------------------------------------------------------------------------
// TopBar — page header used by PageShell
// ---------------------------------------------------------------------------

export function TopBar({
  title,
  eyebrow,
  crumbs,
  actions,
}: {
  title: string;
  eyebrow?: string;
  crumbs?: { href?: string; label: string }[];
  actions?: React.ReactNode;
}) {
  return (
    <div className="border-b border-line bg-surface">
      <div className="mx-auto flex max-w-[1600px] items-start justify-between gap-4 px-6 py-5">
        <div className="min-w-0">
          {crumbs && crumbs.length > 0 ? (
            <nav className="mb-1.5 flex flex-wrap items-center gap-1 text-[12px] font-medium text-subtle">
              {crumbs.map((c, i) => (
                <span key={i} className="flex items-center gap-1">
                  {c.href ? (
                    <Link
                      href={c.href}
                      className="text-subtle transition-colors hover:text-secondary"
                    >
                      {c.label}
                    </Link>
                  ) : (
                    <span className="text-ink">{c.label}</span>
                  )}
                  {i < crumbs.length - 1 ? (
                    <span className="text-muted">/</span>
                  ) : null}
                </span>
              ))}
            </nav>
          ) : eyebrow ? (
            <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] text-secondary">
              {eyebrow}
            </div>
          ) : null}
          <h1 className="truncate text-[28px] font-bold leading-tight tracking-tight text-ink">
            {title}
          </h1>
        </div>
        {actions ? (
          <div className="flex shrink-0 items-center gap-2">{actions}</div>
        ) : null}
      </div>
    </div>
  );
}

/**
 * Utility nav icons re-exported so other components can pull them from
 * a single source of truth.
 */
export const NavIcon = { FileCheck2, Compass, Shield, Sparkles };


// (AccountMenu component lived here previously and gave the avatar
// a sign-out dropdown. Pulled out when we reverted to dev-stub auth.
// The static User-icon button in the TopNav above is the placeholder
// until we re-enable the auth flow. The auth backend code stays in
// the repo — just unwired from the active surface.)
