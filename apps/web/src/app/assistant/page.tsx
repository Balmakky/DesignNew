"use client";

/**
 * /assistant — kept as a redirect so old bookmarks still land
 * somewhere useful. The standalone full-page assistant was replaced by
 * the GlobalAssistant side panel triggered from the top-nav sparkles
 * button. Visiting this URL now goes home and pops the panel open.
 */

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";
import { useAssistant } from "@/src/components/GlobalAssistant";

export default function AssistantRedirectPage() {
  const router = useRouter();
  const assistant = useAssistant();

  useEffect(() => {
    assistant.open();
    router.replace("/");
  }, [assistant, router]);

  return (
    <div className="grid h-full place-items-center text-[13px] text-subtle">
      <span className="inline-flex items-center gap-2">
        <Loader2 size={14} className="animate-spin" /> Opening assistant…
      </span>
    </div>
  );
}
