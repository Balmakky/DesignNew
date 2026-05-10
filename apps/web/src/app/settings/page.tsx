"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowRight, Check, Loader2, Sparkles, UsersRound, Zap } from "lucide-react";
import { api } from "@/src/lib/api";
import type {
  IngestionModelConfig,
  IngestionModelOption,
  IngestionModelTier,
  SystemConfig,
} from "@/src/lib/types";
import {
  Badge,
  Button,
  Divider,
  FieldLabel,
  PageShell,
  Panel,
  StatusPill,
} from "@/src/components/ui";

const TIER_META: Record<
  IngestionModelTier,
  { label: string; tone: "good" | "brand" | "caution"; icon: JSX.Element }
> = {
  fast: {
    label: "Fastest",
    tone: "good",
    icon: <Zap size={11} />,
  },
  balanced: {
    label: "Balanced",
    tone: "brand",
    icon: <Sparkles size={11} />,
  },
  premium: {
    label: "Premium",
    tone: "caution",
    icon: <Sparkles size={11} />,
  },
};

export default function SettingsPage() {
  const [config, setConfig] = useState<SystemConfig | null>(null);
  const [model, setModel] = useState<IngestionModelConfig | null>(null);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<{ kind: "good" | "risk"; text: string } | null>(null);

  useEffect(() => {
    refresh();
  }, []);

  async function refresh() {
    try {
      const [cfg, modelCfg] = await Promise.all([
        api.systemConfig().catch(() => null),
        api.ingestionModel().catch(() => null),
      ]);
      setConfig(cfg);
      setModel(modelCfg);
    } catch {
      /* handled individually */
    }
  }

  async function pickModel(optionId: string | null) {
    if (saving) return;
    setSaving(true);
    setNotice(null);
    try {
      const updated = await api.setIngestionModel(optionId);
      setModel(updated);
      // System config also reflects the model — refresh it so the status
      // card up top stays in sync.
      const cfg = await api.systemConfig().catch(() => null);
      setConfig(cfg);
      setNotice({
        kind: "good",
        text:
          optionId === null
            ? "Reverted to the environment default ingestion model."
            : `Ingestion model set to ${updated.current_model}. Applies to newly uploaded documents.`,
      });
    } catch (err) {
      setNotice({
        kind: "risk",
        text: err instanceof Error ? err.message : "Failed to update ingestion model",
      });
    } finally {
      setSaving(false);
    }
  }

  const options = [...(model?.options ?? [])].sort(
    (a, b) => a.cost_rank - b.cost_rank,
  );

  return (
    <PageShell title="Settings" eyebrow="Workspace configuration">
      <div className="grid max-w-4xl gap-5">
        {/* -------------------- Team / org management -------------------- */}
        <Panel padded tone="raised">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-start gap-3">
              <span
                className="grid h-10 w-10 shrink-0 place-items-center rounded-md bg-secondary/10 text-secondary"
                aria-hidden
              >
                <UsersRound size={18} />
              </span>
              <div>
                <h2 className="text-base font-semibold tracking-tightest text-ink">
                  Team & organization
                </h2>
                <p className="mt-1 max-w-xl text-[13px] leading-6 text-subtle">
                  Invite teammates by email, manage roles (Owner / Member),
                  and review pending invitations. Members see all KB
                  documents and projects in your organization. Submissions
                  and review sessions stay private to the user who created
                  them.
                </p>
              </div>
            </div>
            <Link
              href="/settings/members"
              className="focus-ring inline-flex shrink-0 items-center gap-1.5 rounded-md bg-secondary px-4 py-2 text-[13px] font-semibold text-white hover:bg-secondary/90"
            >
              Manage members
              <ArrowRight size={14} />
            </Link>
          </div>
        </Panel>

        {/* -------------------- Ingestion model picker -------------------- */}
        <Panel padded tone="raised">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-base font-semibold tracking-tightest text-ink">
                Ingestion model
              </h2>
              <p className="mt-1 max-w-2xl text-[13px] leading-6 text-subtle">
                Pick the Anthropic model used to extract requirements from
                newly uploaded knowledge base documents. Analysis, review,
                and KB Copilot always use the premium model regardless of
                this setting — this picker only affects bulk ingestion cost
                and quality.
              </p>
            </div>
            {model ? (
              <div className="flex shrink-0 items-center gap-2">
                <StatusPill
                  value={model.is_override ? "override" : "env default"}
                  tone={model.is_override ? "brand" : "neutral"}
                  dot
                />
                {model.is_override ? (
                  <Button
                    tone="ghost"
                    size="sm"
                    onClick={() => pickModel(null)}
                    disabled={saving}
                  >
                    Reset to env default
                  </Button>
                ) : null}
              </div>
            ) : null}
          </div>

          {notice ? (
            <div
              className={`mt-3 rounded-md border px-3 py-2 text-[13px] ${
                notice.kind === "good"
                  ? "border-good/30 bg-good-soft text-good"
                  : "border-risk/30 bg-risk-soft text-risk"
              }`}
            >
              {notice.text}
            </div>
          ) : null}

          <Divider className="my-4" />

          {!model ? (
            <div className="flex items-center gap-2 py-4 text-[13px] text-subtle">
              <Loader2 size={14} className="animate-spin" /> Loading models…
            </div>
          ) : (
            <div className="grid gap-3 md:grid-cols-3">
              {options.map((option) => (
                <ModelCard
                  key={option.id}
                  option={option}
                  selected={option.id === model.current_model}
                  envDefault={option.id === model.env_default}
                  onPick={() => pickModel(option.id)}
                  disabled={saving}
                />
              ))}
            </div>
          )}

          {model ? (
            <div className="mt-4 grid gap-1 rounded-md border border-hairline bg-panel/50 px-3 py-2 text-[12px] text-subtle">
              <div className="flex items-center justify-between">
                <span>Provider</span>
                <span className="font-mono text-ink">{model.provider}</span>
              </div>
              <div className="flex items-center justify-between">
                <span>Current model</span>
                <span className="font-mono text-ink">{model.current_model}</span>
              </div>
              <div className="flex items-center justify-between">
                <span>Environment default</span>
                <span className="font-mono">{model.env_default}</span>
              </div>
            </div>
          ) : null}
        </Panel>

        {/* -------------------- Platform status -------------------- */}
        <Panel padded>
          <div className="flex items-center justify-between gap-3">
            <div>
              <h2 className="text-base font-semibold tracking-tightest text-ink">
                Platform status
              </h2>
              <p className="mt-1 text-[13px] text-subtle">
                Live adapter and provider state as reported by the API.
              </p>
            </div>
            {config ? (
              <StatusPill value={config.llm_enabled ? "enabled" : "fallback"} dot />
            ) : null}
          </div>

          <Divider className="my-4" />

          <div className="grid gap-2 text-[13px]">
            <Row label="LLM (analysis)" value={config?.llm_model} />
            <Row label="LLM (ingestion)" value={config?.ingestion_llm_model} />
            <Row
              label="Ingestion batch size"
              value={config?.ingestion_batch_size?.toString()}
            />
            <Row
              label="Embeddings"
              value={
                config
                  ? `${config.embedding_provider} (${config.embedding_dimensions}d)`
                  : undefined
              }
            />
            <Row label="Retriever reranker" value={config?.retriever_reranker} />
            <Row
              label="RRF k"
              value={config?.retriever_rrf_k?.toString()}
            />
            <Row label="Document adapter" value={config?.document_adapter} />
            <Row label="Storage adapter" value={config?.storage_adapter} />
          </div>
        </Panel>

        {/* -------------------- Auth info -------------------- */}
        <Panel padded>
          <div>
            <h2 className="text-base font-semibold tracking-tightest text-ink">
              Authentication
            </h2>
            <p className="mt-1 text-[13px] text-subtle">
              Real signup / login is wired through the API session layer.
              Sessions are signed with{" "}
              <span className="font-mono">AUTH_SECRET</span> and live in a
              cookie for {30} days. Change keys go through{" "}
              <Link
                href="/forgot-password"
                className="font-medium text-secondary hover:underline"
              >
                forgot password
              </Link>
              .
            </p>
            <p className="mt-3 rounded-md border border-line bg-panel p-3 text-[12px] text-subtle">
              When <span className="font-mono">AUTH_SECRET</span> is unset
              in <span className="font-mono">.env</span>, the API silently
              falls back to a dev-stub user
              (<span className="font-mono">{"DEV_AUTH_EMAIL"}</span>) — only
              use that locally; never in production.
            </p>
          </div>
        </Panel>
      </div>
    </PageShell>
  );
}

function ModelCard({
  option,
  selected,
  envDefault,
  onPick,
  disabled,
}: {
  option: IngestionModelOption;
  selected: boolean;
  envDefault: boolean;
  onPick: () => void;
  disabled: boolean;
}) {
  const tier = TIER_META[option.tier];
  return (
    <button
      type="button"
      onClick={onPick}
      disabled={disabled || selected}
      className={`focus-ring relative flex flex-col gap-3 rounded-lg border p-4 text-left transition-all ${
        selected
          ? "border-brand bg-brand-soft/50 shadow-raised"
          : "border-hairline bg-surface hover:border-brand/40 hover:shadow-soft disabled:opacity-60"
      }`}
    >
      {selected ? (
        <span className="absolute right-3 top-3 grid h-6 w-6 place-items-center rounded-full bg-brand-600 text-white">
          <Check size={12} />
        </span>
      ) : null}
      <div className="flex items-center gap-2">
        <Badge tone={tier.tone}>
          {tier.icon}
          {tier.label}
        </Badge>
        {envDefault ? (
          <Badge tone="neutral" mono>
            env default
          </Badge>
        ) : null}
      </div>
      <div>
        <div className="text-[14px] font-semibold text-ink">{option.label}</div>
        <div className="mt-0.5 font-mono text-[11px] text-subtle">{option.id}</div>
      </div>
      <p className="text-[12px] leading-5 text-subtle">{option.description}</p>
      <div className="mt-auto flex items-center justify-between text-[11px] text-subtle">
        <span className="tabular-nums">
          Cost rank {option.cost_rank}
          <span className="text-muted"> / {3}</span>
        </span>
        <span className="font-medium text-ink">
          {selected ? "Active" : "Tap to select"}
        </span>
      </div>
    </button>
  );
}

function Row({ label, value }: { label: string; value?: string | null }) {
  return (
    <div className="flex items-center justify-between gap-3 border-b border-hairline/60 pb-2 last:border-none last:pb-0">
      <span className="text-subtle">{label}</span>
      <span className="font-mono text-[12px] text-ink">
        {value ?? <span className="text-muted">—</span>}
      </span>
    </div>
  );
}
