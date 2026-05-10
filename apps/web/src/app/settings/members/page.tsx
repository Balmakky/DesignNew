"use client";

import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  CheckCircle2,
  Loader2,
  Mail,
  Plus,
  ShieldCheck,
  Trash2,
  UserMinus,
  UserPlus,
  X,
} from "lucide-react";
import {
  ApiError,
  auth,
  org,
  type CurrentUser,
  type OrgInvite,
  type OrgMember,
} from "@/src/lib/api";
import { PageShell } from "@/src/components/ui";
import { useCurrentUser } from "@/src/components/AuthGate";

/**
 * Settings → Members.
 *
 * Owner-only management surface for the org's people:
 *   - List members + role + last-active
 *   - Invite by email (defaults to Member)
 *   - Promote / demote between Owner and Member
 *   - Remove from org
 *   - Pending invites with revoke
 *
 * Last-Owner safeguard is enforced server-side; the UI surfaces a
 * 400 detail message inline when you try to demote / remove the
 * sole Owner.
 */

export default function MembersPage() {
  const router = useRouter();
  // Fetch /me directly on mount so the role check always reflects the
  // current backend state. Don't rely on the shared AuthGate cache —
  // it doesn't refresh between Next.js soft navigations and can carry
  // stale data from before the API gained the role field.
  const cached = useCurrentUser();
  const [me, setMe] = useState<CurrentUser | null>(cached);
  useEffect(() => {
    let cancelled = false;
    auth
      .meSoft()
      .then((u) => {
        if (cancelled) return;
        if (u === null) {
          // No session — punt to /login with a return path so the user
          // lands back here after auth instead of on the home page.
          router.replace("/login?next=/settings/members");
          return;
        }
        setMe(u);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [router]);
  const isOwner = me?.role === "owner";

  const [members, setMembers] = useState<OrgMember[]>([]);
  const [invites, setInvites] = useState<OrgInvite[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [inviteOpen, setInviteOpen] = useState(false);

  async function refresh() {
    setLoading(true);
    setError(null);
    try {
      const [m, i] = await Promise.all([
        org.listMembers(),
        isOwner ? org.listInvites().catch(() => []) : Promise.resolve([]),
      ]);
      setMembers(m);
      setInvites(i);
    } catch (err) {
      // Punt to /login on 401 instead of stranding the user on a
      // page they can't use — they probably just need to sign in.
      if (err instanceof ApiError && err.status === 401) {
        router.replace("/login?next=/settings/members");
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load members");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOwner]);

  const ownerCount = useMemo(
    () => members.filter((m) => m.role === "owner").length,
    [members],
  );

  async function handleRoleChange(member: OrgMember, role: "owner" | "member") {
    setBusy(member.user_id);
    try {
      const updated = await org.updateRole(member.user_id, role);
      setMembers((prev) =>
        prev.map((m) => (m.user_id === member.user_id ? updated : m)),
      );
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to change role");
    } finally {
      setBusy(null);
    }
  }

  async function handleRemove(member: OrgMember) {
    if (
      !window.confirm(
        `Remove ${member.display_name} from the organization? They lose access immediately. Their submissions stay on the project but become Owner-only visible.`,
      )
    )
      return;
    setBusy(member.user_id);
    try {
      await org.removeMember(member.user_id);
      setMembers((prev) => prev.filter((m) => m.user_id !== member.user_id));
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to remove member");
    } finally {
      setBusy(null);
    }
  }

  async function handleRevokeInvite(invite: OrgInvite) {
    if (!window.confirm(`Revoke the invite to ${invite.email}?`)) return;
    setBusy(invite.id);
    try {
      await org.revokeInvite(invite.id);
      setInvites((prev) => prev.filter((i) => i.id !== invite.id));
    } catch (err) {
      alert(err instanceof Error ? err.message : "Failed to revoke invite");
    } finally {
      setBusy(null);
    }
  }

  return (
    <PageShell
      title="Members"
      width="default"
      crumbs={[
        { label: "Home", href: "/" },
        { label: "Settings", href: "/settings" },
        { label: "Members" },
      ]}
    >
      <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[20px] font-semibold tracking-tight text-ink">
            Members & invites
          </h1>
          <p className="mt-1 text-[13px] text-subtle">
            {isOwner
              ? "Invite teammates, change roles, and manage who has access to your organization."
              : "Everyone in your organization. Only Owners can invite new members."}
          </p>
        </div>
        {isOwner ? (
          <button
            type="button"
            onClick={() => setInviteOpen(true)}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-2 text-[13px] font-semibold text-white shadow-soft hover:bg-secondary/90"
          >
            <UserPlus size={14} /> Invite member
          </button>
        ) : null}
      </div>

      {error ? (
        <div className="mb-4 rounded-md border border-risk/30 bg-risk-soft px-4 py-3 text-[13px] text-risk">
          {error}
        </div>
      ) : null}

      {loading ? (
        <div className="rounded-md border border-hairline bg-surface p-8 text-center text-[13px] text-subtle">
          <Loader2 size={16} className="mx-auto animate-spin" />
          <p className="mt-2">Loading members…</p>
        </div>
      ) : (
        <>
          {/* Pending invites */}
          {isOwner && invites.length > 0 ? (
            <section className="mb-6 overflow-hidden rounded-xl border border-hairline bg-surface shadow-soft">
              <header className="border-b border-hairline px-4 py-3">
                <h2 className="text-[14px] font-semibold text-ink">
                  Pending invites
                </h2>
                <p className="mt-0.5 text-[11.5px] text-subtle">
                  {invites.length} {invites.length === 1 ? "invite" : "invites"}{" "}
                  awaiting acceptance.
                </p>
              </header>
              <ul className="divide-y divide-hairline">
                {invites.map((invite) => (
                  <li
                    key={invite.id}
                    className="flex items-center gap-3 px-4 py-3"
                  >
                    <Mail
                      size={16}
                      className="shrink-0 text-secondary"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="text-[13px] font-medium text-ink">
                        {invite.email}
                      </div>
                      <div className="mt-0.5 text-[11.5px] text-subtle">
                        Invited {relativeDate(invite.created_at)}
                        {invite.invited_by_name ? (
                          <> by {invite.invited_by_name}</>
                        ) : null}{" "}
                        as {invite.role}.
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleRevokeInvite(invite)}
                      disabled={busy === invite.id}
                      className="focus-ring inline-flex items-center gap-1 rounded px-2 py-1 text-[11.5px] font-semibold text-risk hover:bg-risk-soft/50 disabled:opacity-50"
                    >
                      <X size={11} /> Revoke
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          {/* Members */}
          <section className="overflow-hidden rounded-xl border border-hairline bg-surface shadow-soft">
            <header className="border-b border-hairline px-4 py-3">
              <h2 className="text-[14px] font-semibold text-ink">
                Members
              </h2>
              <p className="mt-0.5 text-[11.5px] text-subtle">
                {members.length}{" "}
                {members.length === 1 ? "person" : "people"} in your
                organization · {ownerCount}{" "}
                {ownerCount === 1 ? "Owner" : "Owners"}.
              </p>
            </header>
            <ul className="divide-y divide-hairline">
              {members.map((member) => {
                const isMe = member.user_id === me?.user_id;
                const onlyOwner =
                  member.role === "owner" && ownerCount === 1;
                return (
                  <li
                    key={member.user_id}
                    className="flex flex-wrap items-center gap-3 px-4 py-3"
                  >
                    <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-secondary-soft text-[12px] font-semibold text-secondary">
                      {(member.display_name || member.email)
                        .slice(0, 2)
                        .toUpperCase()}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[13.5px] font-medium text-ink">
                          {member.display_name}
                        </span>
                        {isMe ? (
                          <span className="rounded-full bg-panel px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.05em] text-subtle">
                            You
                          </span>
                        ) : null}
                        {member.role === "owner" ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-secondary-soft px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] text-secondary">
                            <ShieldCheck size={10} /> Owner
                          </span>
                        ) : (
                          <span className="rounded-full bg-panel px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-[0.05em] text-subtle">
                            Member
                          </span>
                        )}
                      </div>
                      <div className="mt-0.5 text-[11.5px] text-subtle">
                        {member.email}
                      </div>
                    </div>
                    {isOwner && !isMe ? (
                      <div className="flex items-center gap-1.5">
                        <select
                          value={member.role}
                          onChange={(e) =>
                            handleRoleChange(
                              member,
                              e.target.value as "owner" | "member",
                            )
                          }
                          disabled={busy === member.user_id || onlyOwner}
                          title={
                            onlyOwner
                              ? "This is the only Owner. Promote another member first."
                              : undefined
                          }
                          className="focus-ring rounded-md border border-line bg-surface px-2 py-1 text-[12px] text-ink disabled:opacity-50"
                        >
                          <option value="owner">Owner</option>
                          <option value="member">Member</option>
                        </select>
                        <button
                          type="button"
                          onClick={() => handleRemove(member)}
                          disabled={busy === member.user_id || onlyOwner}
                          title={
                            onlyOwner
                              ? "Can't remove the only Owner."
                              : "Remove from organization"
                          }
                          className="focus-ring inline-flex items-center gap-1 rounded px-2 py-1 text-[11.5px] font-semibold text-risk hover:bg-risk-soft/50 disabled:opacity-50"
                        >
                          <UserMinus size={11} />
                        </button>
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </section>
        </>
      )}

      {inviteOpen ? (
        <InviteModal
          onClose={() => setInviteOpen(false)}
          onCreated={async (created) => {
            setInvites((prev) => [created, ...prev]);
            setInviteOpen(false);
          }}
        />
      ) : null}
    </PageShell>
  );
}

// ---------------------------------------------------------------------------
// Invite modal
// ---------------------------------------------------------------------------

function InviteModal({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (created: OrgInvite) => void;
}) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<"owner" | "member">("member");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!email.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const created = await org.sendInvite(email.trim(), role);
      onCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send invite");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 px-6 py-8 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <form
        onSubmit={submit}
        className="flex w-full max-w-md flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-raised"
      >
        <header className="border-b border-line px-5 py-4">
          <h2 className="text-[16px] font-semibold text-ink">Invite a member</h2>
          <p className="mt-0.5 text-[12.5px] text-subtle">
            We&rsquo;ll email them a signed invite link valid for 7 days.
          </p>
        </header>
        <div className="space-y-3 px-5 py-4">
          <label className="block">
            <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-subtle">
              Work email
            </span>
            <input
              type="email"
              required
              autoFocus
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="teammate@yourcompany.com"
              className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
            />
          </label>
          <label className="block">
            <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-subtle">
              Role
            </span>
            <select
              value={role}
              onChange={(e) => setRole(e.target.value as "owner" | "member")}
              className="focus-ring mt-1 w-full rounded-md border border-line bg-surface px-3 py-2 text-[14px] text-ink"
            >
              <option value="member">
                Member — uses the platform, creates their own sessions
              </option>
              <option value="owner">
                Owner — full control, can invite others and manage projects
              </option>
            </select>
          </label>
          {error ? (
            <div className="rounded-md border border-risk/30 bg-risk-soft px-3 py-2 text-[12.5px] text-risk">
              <AlertCircle size={12} className="mr-1 inline" />
              {error}
            </div>
          ) : null}
        </div>
        <footer className="flex items-center justify-end gap-2 border-t border-line bg-panel/30 px-5 py-3">
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="focus-ring rounded-md border border-line bg-surface px-3 py-1.5 text-[13px] font-semibold text-ink hover:bg-panel disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={busy || !email.trim()}
            className="focus-ring inline-flex items-center gap-1.5 rounded-md bg-secondary px-3 py-1.5 text-[13px] font-semibold text-white hover:bg-secondary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? (
              <Loader2 size={12} className="animate-spin" />
            ) : (
              <Mail size={12} />
            )}
            Send invite
          </button>
        </footer>
      </form>
    </div>
  );
}

function relativeDate(iso: string): string {
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return iso;
  const diff = Date.now() - ts;
  const min = 60_000;
  const hr = 60 * min;
  const day = 24 * hr;
  if (diff < hr) return "just now";
  if (diff < day) return `${Math.round(diff / hr)}h ago`;
  if (diff < 7 * day) return `${Math.round(diff / day)}d ago`;
  return new Date(ts).toLocaleDateString();
}

const _Unused = { CheckCircle2, Plus, Trash2 };
void _Unused;
