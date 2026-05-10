import type { Config } from "tailwindcss";

/**
 * WhiteHelmet AI Design Analysis — design tokens.
 *
 * Brand system:
 *   - Primary (near-black) for CTAs + top chrome.
 *   - Secondary purple used sparingly for the AI-assistant accent.
 *   - Surface stack on a light grey canvas (`bg` #F7F7F9).
 *   - Card accent stripes (blue / red / teal) differentiate card types
 *     without tinting the whole panel.
 *   - Alerts use dedicated green / amber / red with matching softs.
 *   - 4px corner radius everywhere, 1px hairlines in #E6EBEC.
 *   - Geist is the primary typeface (loaded via next/font in layout.tsx).
 */
const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        // Copy ladder
        ink: "#0C0C0E",
        subtle: "#5A5E66",
        muted: "#8A8F97",
        faint: "#B5B8BF",

        // Canvas + surfaces
        bg: "#F7F7F9",
        surface: "#FFFFFF",
        "surface-raised": "#FFFFFF",
        panel: "#F1F2F5",
        cream: "#F7F7F9",
        line: "#E6EBEC",
        hairline: "#EEF1F2",

        // Header / dark chrome
        "header-bg": "#010101",
        "header-line": "#1A1A1D",
        "header-ink": "#FFFFFF",
        "header-subtle": "#9C9EA4",

        // Brand primary (near-black)
        brand: "#2C2C2C",
        "brand-ink": "#000000",
        "brand-600": "#2C2C2C",
        "brand-700": "#1C1C1C",
        "brand-soft": "#E7E7EA",

        // Brand secondary (purple — AI assistant / highlights)
        secondary: "#5234BC",
        "secondary-ink": "#3B1E99",
        "secondary-600": "#6142D5",
        "secondary-700": "#735FE1",
        "secondary-soft": "#ECE6FB",

        // Card accent stripes (left-border on cards) — not for fills
        "accent-blue": "#444BE7",
        "accent-red": "#D52954",
        "accent-teal": "#00A48D",

        // Status / alert palette
        good: "#26923B",
        "good-soft": "#E7F6EB",
        caution: "#B7860B",
        "caution-soft": "#FFF6DC",
        risk: "#D13545",
        "risk-soft": "#FDECEE",
        alert: "#FF5F67",

        // Accent — non-status highlights
        accent: "#444BE7",
        "accent-soft": "#E9EAFB",
      },
      boxShadow: {
        soft: "0 1px 2px rgba(12, 12, 14, 0.04), 0 1px 4px rgba(12, 12, 14, 0.04)",
        raised:
          "0 1px 2px rgba(12, 12, 14, 0.05), 0 6px 18px rgba(12, 12, 14, 0.06)",
        overlay:
          "0 4px 10px rgba(12, 12, 14, 0.06), 0 24px 60px rgba(12, 12, 14, 0.10)",
        focus: "0 0 0 3px rgba(82, 52, 188, 0.22)",
        inset: "inset 0 1px 2px rgba(12, 12, 14, 0.04)",
      },
      fontFamily: {
        sans: [
          "var(--font-geist-sans)",
          "ui-sans-serif",
          "-apple-system",
          "BlinkMacSystemFont",
          "\"Segoe UI\"",
          "Inter",
          "Roboto",
          "\"Helvetica Neue\"",
          "sans-serif",
        ],
        mono: [
          "var(--font-geist-mono)",
          "ui-monospace",
          "SFMono-Regular",
          "\"SF Mono\"",
          "Menlo",
          "monospace",
        ],
      },
      fontSize: {
        "2xs": ["0.6875rem", { lineHeight: "1rem" }],
        "3xs": ["0.625rem", { lineHeight: "0.9rem" }],
      },
      borderRadius: {
        // Tokens: 4px (default), 6px, 8px, 12px. The spec calls for 4px
        // on almost every surface.
        DEFAULT: "4px",
        sm: "2px",
        md: "4px",
        lg: "6px",
        xl: "8px",
        "2xl": "12px",
      },
      letterSpacing: {
        tightest: "-0.02em",
      },
      transitionTimingFunction: {
        "soft-out": "cubic-bezier(0.22, 0.61, 0.36, 1)",
      },
      keyframes: {
        // Phase 5 — small library of custom keyframes for the
        // platform's micro-animations. Kept tasteful and subtle on
        // purpose: this is a professional reviewer tool, not a
        // landing-page demo.
        "fade-in": {
          "0%": { opacity: "0" },
          "100%": { opacity: "1" },
        },
        "fade-in-up": {
          "0%": { opacity: "0", transform: "translateY(4px)" },
          "100%": { opacity: "1", transform: "translateY(0)" },
        },
        "fade-in-up-md": {
          "0%": { opacity: "0", transform: "translateY(8px)" },
          "100%": { opacity: "1", transform: "translateY(0)" },
        },
        "scale-in": {
          "0%": { opacity: "0", transform: "scale(0.96)" },
          "100%": { opacity: "1", transform: "scale(1)" },
        },
        "pulse-soft": {
          "0%, 100%": { opacity: "1" },
          "50%": { opacity: "0.6" },
        },
        shimmer: {
          "0%": { backgroundPosition: "-200% 0" },
          "100%": { backgroundPosition: "200% 0" },
        },
        // Slides a soft white sheen across a progress bar, giving the
        // appearance of forward motion even while ``percent`` is
        // pinned at a single value between server polls. Used by the
        // review-progress timeline so a long synthesis stage doesn't
        // *feel* hung.
        "progress-sheen": {
          "0%": { transform: "translateX(-100%)" },
          "100%": { transform: "translateX(420%)" },
        },
        // Concentric ring that expands outward and fades — wraps an
        // agent-status dot to make the "Asif is working" indicator
        // breathe. Two of these stacked at staggered delays produce a
        // continuous ripple. Tuned subtle on purpose: the platform is
        // a professional tool, not a marketing landing page.
        "halo-pulse": {
          "0%": { transform: "scale(0.9)", opacity: "0.55" },
          "70%": { transform: "scale(2.4)", opacity: "0" },
          "100%": { transform: "scale(2.4)", opacity: "0" },
        },
        // Three-dot typing indicator. Used standalone (chat-style
        // "Asif is thinking…") and inside the live-row stage label.
        // The three child dots use animation-delay 0 / 160ms / 320ms
        // to phase the bounce so they don't all peak together.
        "bounce-dot": {
          "0%, 80%, 100%": {
            transform: "translateY(0)",
            opacity: "0.45",
          },
          "40%": {
            transform: "translateY(-3px)",
            opacity: "1",
          },
        },
        // Soft breathing scale for AI-icon backplates — subtle 4%
        // size oscillation paired with a hue-stable purple fill so it
        // reads as "alive" without being a distracting heartbeat.
        "agent-breathe": {
          "0%, 100%": { transform: "scale(1)" },
          "50%": { transform: "scale(1.06)" },
        },
        // Side-drawer slide — translates from off-screen-right into
        // place. Used by the RFI side panel and any future drawers
        // (project register, finding detail when we move that off the
        // 3-pane reviewer, etc.).
        "slide-in-right": {
          "0%": { transform: "translateX(100%)" },
          "100%": { transform: "translateX(0)" },
        },
      },
      animation: {
        "fade-in": "fade-in 200ms ease-out both",
        "fade-in-up": "fade-in-up 240ms cubic-bezier(0.22, 0.61, 0.36, 1) both",
        "fade-in-up-md":
          "fade-in-up-md 320ms cubic-bezier(0.22, 0.61, 0.36, 1) both",
        "scale-in": "scale-in 200ms cubic-bezier(0.22, 0.61, 0.36, 1) both",
        "pulse-soft": "pulse-soft 1.6s ease-in-out infinite",
        shimmer: "shimmer 1.6s linear infinite",
        "progress-sheen": "progress-sheen 2.2s ease-in-out infinite",
        "halo-pulse": "halo-pulse 1.8s cubic-bezier(0.4, 0, 0.6, 1) infinite",
        "bounce-dot": "bounce-dot 1.4s ease-in-out infinite",
        "agent-breathe": "agent-breathe 2.4s ease-in-out infinite",
        "slide-in-right":
          "slide-in-right 220ms cubic-bezier(0.22, 0.61, 0.36, 1) both",
      },
    },
  },
  plugins: [],
};

export default config;
