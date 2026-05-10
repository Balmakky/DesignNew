/**
 * Stable, observable file upload queue.
 *
 * Why this exists: the previous KB upload path was a sequential for-loop
 * around `fetch()`. Two problems with that:
 *   1. No real upload progress — the user couldn't tell whether a file
 *      was 5%, 95%, or stuck.
 *   2. A transient network error on file 4 of 10 killed file 4 with
 *      no automatic retry, so the user had to manually retry the
 *      whole batch.
 *
 * This module wraps each file in a small state machine (queued →
 * uploading → success | failed → maybe retried) and runs up to N in
 * parallel. Each upload uses XMLHttpRequest because `fetch` doesn't
 * expose upload progress events in browsers. Failed uploads retry
 * automatically with exponential backoff (3 attempts, 1s/2s/4s).
 *
 * The caller subscribes to state changes via a callback and re-renders
 * whenever any item moves. The queue resolves when every item is in a
 * terminal state.
 */

export type UploadStatus =
  | "queued"
  | "uploading"
  | "success"
  | "failed";

export type UploadItem = {
  id: string;
  file: File;
  status: UploadStatus;
  progress: number; // 0..1
  attempts: number;
  error?: string;
  /** HTTP status of the last response (success or failure). */
  responseStatus?: number;
};

export type UploadOptions = {
  /** Max in-flight uploads at any time. 3 is a sweet spot for tunneled
   *  setups — enough to mask single-file latency, low enough to not
   *  hammer Cloudflare's per-connection budget. */
  concurrency?: number;
  /** Max retry attempts per file. 1st attempt + N retries. */
  maxAttempts?: number;
  /** Initial backoff delay in ms; doubled per retry. */
  retryBaseMs?: number;
  /** Notify the caller every time any item changes state. */
  onChange?: (items: UploadItem[]) => void;
};

export type UploadResult = {
  succeeded: UploadItem[];
  failed: UploadItem[];
};

function genId(): string {
  return Math.random().toString(36).slice(2) + Date.now().toString(36);
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}

/**
 * Run a single XHR upload with progress events.
 * Resolves with the parsed JSON response (or null for empty bodies).
 * Rejects on non-2xx status or network error.
 */
async function uploadOne(
  url: string,
  file: File,
  fieldName: string,
  onProgress: (pct: number) => void,
): Promise<{ status: number; body: unknown }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    // Send the session cookie. Required for cross-origin XHR
    // (NEXT_PUBLIC_API_BASE_URL pointing at a different host); harmless
    // for same-origin (cookie would be sent anyway).
    xhr.withCredentials = true;
    xhr.upload.addEventListener("progress", (e) => {
      if (e.lengthComputable) {
        onProgress(e.loaded / e.total);
      }
    });
    xhr.addEventListener("load", () => {
      // 2xx = success; everything else is a failure we surface so the
      // queue can decide whether to retry.
      if (xhr.status >= 200 && xhr.status < 300) {
        let body: unknown = null;
        try {
          body = xhr.responseText ? JSON.parse(xhr.responseText) : null;
        } catch {
          body = xhr.responseText;
        }
        resolve({ status: xhr.status, body });
      } else {
        // Try to extract a FastAPI-style {detail: "..."} from the body.
        let detail = xhr.responseText || `HTTP ${xhr.status}`;
        try {
          const parsed = JSON.parse(xhr.responseText);
          if (parsed && typeof parsed.detail === "string") {
            detail = parsed.detail;
          }
        } catch {
          /* not JSON */
        }
        const err = new Error(detail) as Error & { status?: number };
        err.status = xhr.status;
        reject(err);
      }
    });
    xhr.addEventListener("error", () => {
      reject(new Error("Network error"));
    });
    xhr.addEventListener("abort", () => {
      reject(new Error("Upload aborted"));
    });
    xhr.addEventListener("timeout", () => {
      reject(new Error("Upload timed out"));
    });

    const form = new FormData();
    form.append(fieldName, file);
    xhr.send(form);
  });
}

/**
 * Whether a failed upload should be retried.
 * 4xx errors are user-fixable (validation, file too big) — retrying
 * won't help. 5xx and network errors are transient enough to retry.
 */
function isRetryable(err: unknown): boolean {
  const status = (err as { status?: number })?.status;
  if (status == null) return true; // network / abort / timeout
  if (status >= 500) return true;
  return false;
}

/**
 * Run a queue of file uploads with bounded concurrency and per-file
 * retry. Resolves when every item is in a terminal state.
 *
 * `urlFor` lets the caller compute the URL per file — useful when the
 * URL contains query params that depend on the file (e.g. role,
 * version label).
 */
export async function runUploadQueue(
  files: File[],
  urlFor: (file: File) => string,
  opts: UploadOptions = {},
): Promise<UploadResult> {
  const concurrency = Math.max(1, opts.concurrency ?? 3);
  const maxAttempts = Math.max(1, opts.maxAttempts ?? 3);
  const retryBase = Math.max(100, opts.retryBaseMs ?? 1000);
  const onChange = opts.onChange ?? (() => {});

  const items: UploadItem[] = files.map((file) => ({
    id: genId(),
    file,
    status: "queued",
    progress: 0,
    attempts: 0,
  }));

  // Notify after every state mutation. We reassign array contents to
  // trigger React re-renders even though the reference stays stable
  // across calls — callers should treat the array as immutable and copy
  // before storing.
  const notify = () => onChange(items.map((i) => ({ ...i })));
  notify();

  async function processOne(idx: number): Promise<void> {
    const item = items[idx];
    while (item.attempts < maxAttempts) {
      item.attempts += 1;
      item.status = "uploading";
      item.progress = 0;
      item.error = undefined;
      notify();
      try {
        const { status } = await uploadOne(
          urlFor(item.file),
          item.file,
          "upload",
          (pct) => {
            // Throttle notify() to whole percentage points to avoid
            // flooding React on huge files.
            const rounded = Math.floor(pct * 100) / 100;
            if (rounded !== item.progress) {
              item.progress = rounded;
              notify();
            }
          },
        );
        item.status = "success";
        item.progress = 1;
        item.responseStatus = status;
        notify();
        return;
      } catch (err) {
        const message = err instanceof Error ? err.message : "Upload failed";
        const status = (err as { status?: number })?.status;
        item.responseStatus = status;
        if (item.attempts < maxAttempts && isRetryable(err)) {
          // Exponential backoff with a small jitter so a thundering
          // herd of retries doesn't all hit the server at the same
          // millisecond after a transient outage.
          const delay = retryBase * Math.pow(2, item.attempts - 1);
          const jitter = Math.random() * 200;
          item.error = `Retrying (${item.attempts}/${maxAttempts}): ${message}`;
          notify();
          await sleep(delay + jitter);
          continue;
        }
        item.status = "failed";
        item.error = message;
        notify();
        return;
      }
    }
  }

  // Bounded-concurrency runner. We pop indices off a shared cursor so
  // each "worker" picks up the next available item when it finishes
  // its current one.
  let cursor = 0;
  const workers = Array.from({ length: concurrency }, async () => {
    while (true) {
      const idx = cursor;
      cursor += 1;
      if (idx >= items.length) return;
      await processOne(idx);
    }
  });
  await Promise.all(workers);

  return {
    succeeded: items.filter((i) => i.status === "success"),
    failed: items.filter((i) => i.status === "failed"),
  };
}
