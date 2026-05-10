"use client";

import { useEffect } from "react";
import { useParams, useRouter } from "next/navigation";

/**
 * Old /par route now redirects to /context. PAR was renamed to
 * "Review context" in Phase 2 — same data, but framed as the AI's
 * extraction record so users understand it's not a static form they
 * have to keep in sync by hand. Deep links from old emails / bookmarks
 * still land somewhere useful.
 */
export default function ParRedirectPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  useEffect(() => {
    if (params?.id) {
      router.replace(`/submissions/${params.id}/context`);
    }
  }, [params, router]);
  return null;
}
