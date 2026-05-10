"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Building2 } from "lucide-react";
import { api } from "@/src/lib/api";
import {
  Button,
  ButtonLink,
  Input,
  PageShell,
  Panel,
  SectionHeading,
  Select,
  Textarea,
} from "@/src/components/ui";

/**
 * Lightweight Create-Project form.
 *
 * Required: name + phase. Everything else can be filled out later.
 */

const PHASES: { value: string; label: string }[] = [
  { value: "unknown", label: "Unspecified" },
  { value: "schematic", label: "Schematic design" },
  { value: "design_development", label: "Design development" },
  { value: "construction_documents", label: "Construction documents" },
  { value: "permit", label: "Permit review" },
  { value: "bidding", label: "Bidding" },
  {
    value: "construction_administration",
    label: "Construction administration",
  },
];

export default function NewProjectPage() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [projectNumber, setProjectNumber] = useState("");
  const [phase, setPhase] = useState("construction_documents");
  const [address, setAddress] = useState("");
  const [ownerName, setOwnerName] = useState("");
  const [designTeam, setDesignTeam] = useState("");
  const [description, setDescription] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    setError(null);
    try {
      const project = await api.createProject({
        name: name.trim(),
        project_number: projectNumber.trim() || null,
        phase,
        address: address.trim() || null,
        owner_name: ownerName.trim() || null,
        design_team: designTeam.trim() || null,
        description: description.trim() || null,
      });
      router.push(`/projects/${project.id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setSaving(false);
    }
  }

  return (
    <PageShell
      title="New project"
      crumbs={[
        { href: "/", label: "Home" },
        { href: "/projects", label: "Projects" },
        { label: "New" },
      ]}
      actions={
        <ButtonLink href="/projects" tone="ghost" size="sm">
          Cancel
        </ButtonLink>
      }
    >
      <div className="mx-auto max-w-3xl">
        <form onSubmit={onSubmit} className="flex flex-col gap-5">
          <Panel padded stripe="blue">
            <SectionHeading
              title="Identification"
              caption="Name and project number — the rest can be added later."
            />
            <div className="grid gap-4">
              <Input
                label="Project name"
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g. Riverside Offices, Building A"
              />
              <div className="grid gap-4 md:grid-cols-2">
                <Input
                  label="Project number"
                  value={projectNumber}
                  onChange={(e) => setProjectNumber(e.target.value)}
                  placeholder="e.g. 2025-014"
                />
                <Select
                  label="Current phase"
                  value={phase}
                  onChange={(e) => setPhase(e.target.value)}
                >
                  {PHASES.map((p) => (
                    <option key={p.value} value={p.value}>
                      {p.label}
                    </option>
                  ))}
                </Select>
              </div>
            </div>
          </Panel>

          <Panel padded stripe="teal">
            <SectionHeading
              title="Team & location"
              caption="Optional — helps the reviewer know the right people and jurisdiction."
            />
            <div className="grid gap-4">
              <Input
                label="Address"
                value={address}
                onChange={(e) => setAddress(e.target.value)}
                placeholder="e.g. 125 River St, Brooklyn, NY 11201"
              />
              <div className="grid gap-4 md:grid-cols-2">
                <Input
                  label="Owner"
                  value={ownerName}
                  onChange={(e) => setOwnerName(e.target.value)}
                  placeholder="e.g. Riverside Holdings LLC"
                />
                <Input
                  label="Design team"
                  value={designTeam}
                  onChange={(e) => setDesignTeam(e.target.value)}
                  placeholder="e.g. Studio North Architects"
                />
              </div>
              <Textarea
                label="Description"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                rows={3}
                placeholder="Short note about the project — scope, unusual conditions, etc."
              />
            </div>
          </Panel>

          {error ? (
            <div className="rounded border border-risk/30 bg-risk-soft px-3 py-2 text-[13px] text-risk">
              {error}
            </div>
          ) : null}

          <div className="flex items-center justify-end gap-2">
            <ButtonLink href="/projects" tone="neutral" size="md">
              Cancel
            </ButtonLink>
            <Button type="submit" disabled={saving || !name.trim()}>
              <Building2 size={14} />{" "}
              {saving ? "Creating…" : "Create project"}
            </Button>
          </div>
        </form>
      </div>
    </PageShell>
  );
}
