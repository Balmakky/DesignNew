import type { Metadata } from "next";
import { GeistSans } from "geist/font/sans";
import { GeistMono } from "geist/font/mono";
import "./globals.css";
import { TopNav } from "@/src/components/SidebarNav";
import { GlobalAssistantProvider } from "@/src/components/GlobalAssistant";
// AuthGate exists in the repo (components/AuthGate.tsx) but isn't
// wrapped here for now — we're back to dev-stub mode where every
// request auto-resolves to admin@local.dev. Re-enable by wrapping
// children below and setting AUTH_SECRET in .env.

export const metadata: Metadata = {
  title: "WhiteHelmet AI — Design Analysis",
  description:
    "Grounded AI design-compliance review for architects, engineers, and plan reviewers.",
};

/**
 * Root shell.
 *
 * Horizontal top nav (64px, black) sits above a scrollable main pane.
 * Every page owns its own PageShell header inside that pane.
 */
export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html
      lang="en"
      className={`${GeistSans.variable} ${GeistMono.variable}`}
    >
      <body>
        <GlobalAssistantProvider>
          <div className="flex h-screen flex-col overflow-hidden bg-bg">
            <TopNav />
            <main className="flex-1 overflow-y-auto">{children}</main>
          </div>
        </GlobalAssistantProvider>
      </body>
    </html>
  );
}
