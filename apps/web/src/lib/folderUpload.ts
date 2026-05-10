/**
 * Folder drag-drop + concurrent upload helpers.
 *
 * The platform's submission upload step accepts whole folders (your
 * client's design package is 100+ docs spread across drawings/specs/
 * narratives — picking them one-at-a-time isn't viable). This module
 * provides two utilities the wizard composes:
 *
 *   - flattenDirectoryDrop(items) — recurses a DataTransferItemList
 *     using the WebKit FileSystem API. A drop with a folder yields
 *     every file inside it, regardless of nesting depth, as a flat
 *     File[]. Plain file drops pass through unchanged.
 *
 *   - parallelUpload(files, uploadOne, opts) — runs N uploads at a
 *     time (default 4), reporting per-file status as they complete.
 *     Each file independently succeeds or fails; one failure doesn't
 *     stop the rest. Uses the existing single-file upload endpoint
 *     under the hood — no backend changes required.
 *
 * Browser support: directory drops via webkitGetAsEntry are supported
 * in every Chromium-based browser, Safari ≥ 11, and Firefox ≥ 50.
 * On older browsers the directory-traversal call is a no-op and we
 * fall back to dataTransfer.files (top-level files only).
 */

/**
 * Recurse a directory entry, yielding every file underneath it.
 * Internal helper for flattenDirectoryDrop.
 */
async function readDirectoryRecursive(
  entry: any, // FileSystemDirectoryEntry — typed any because TS lib lacks it
): Promise<File[]> {
  const out: File[] = [];

  // The reader is single-shot per call; for directories with >100
  // entries we have to call readEntries() repeatedly until it returns
  // an empty batch. This is the documented WebKit FileSystem API
  // pattern.
  const reader = entry.createReader();

  async function readBatch(): Promise<any[]> {
    return new Promise((resolve, reject) => {
      reader.readEntries(
        (entries: any[]) => resolve(entries),
        (err: unknown) => reject(err),
      );
    });
  }

  while (true) {
    const batch = await readBatch();
    if (batch.length === 0) break;
    for (const child of batch) {
      if (child.isFile) {
        const file = await new Promise<File>((resolve, reject) => {
          child.file(
            (f: File) => resolve(f),
            (err: unknown) => reject(err),
          );
        });
        out.push(file);
      } else if (child.isDirectory) {
        const nested = await readDirectoryRecursive(child);
        out.push(...nested);
      }
    }
  }

  return out;
}

/**
 * Flatten a drag-drop DataTransferItemList into a File[]. Folders
 * recurse; plain files pass through. Returns an empty array if the
 * browser doesn't support webkitGetAsEntry.
 *
 * Use this from the drop handler INSTEAD of dataTransfer.files when
 * you want folder drops to work — dataTransfer.files only contains
 * top-level files.
 */
export async function flattenDirectoryDrop(
  items: DataTransferItemList | null,
): Promise<File[]> {
  if (!items || items.length === 0) return [];
  const out: File[] = [];
  // Snapshot the items because the list is invalidated when the drop
  // event handler returns.
  const snap: DataTransferItem[] = [];
  for (let i = 0; i < items.length; i++) snap.push(items[i]);

  await Promise.all(
    snap.map(async (item) => {
      if (item.kind !== "file") return;
      const entry: any =
        typeof (item as any).webkitGetAsEntry === "function"
          ? (item as any).webkitGetAsEntry()
          : null;
      if (!entry) {
        // Older browser — fall back to the synchronous file accessor.
        const file = item.getAsFile();
        if (file) out.push(file);
        return;
      }
      if (entry.isFile) {
        const file = await new Promise<File>((resolve, reject) => {
          entry.file(
            (f: File) => resolve(f),
            (err: unknown) => reject(err),
          );
        });
        out.push(file);
      } else if (entry.isDirectory) {
        const nested = await readDirectoryRecursive(entry);
        out.push(...nested);
      }
    }),
  );

  return out;
}

// ---------------------------------------------------------------------------
// Concurrent upload pool
// ---------------------------------------------------------------------------

export type UploadStatus = "queued" | "uploading" | "done" | "failed";

export type FileSlot = {
  /** Unique key per file — used by React to avoid re-render thrash. */
  key: string;
  file: File;
  status: UploadStatus;
  error?: string;
  /** Whatever the upload function returned on success — typically the
   *  newly-created SubmissionFile row. Caller can use this to update
   *  the parent component's files list as each upload lands. */
  result?: unknown;
};

export type ParallelUploadOptions = {
  /** Maximum concurrent uploads. 4 is a good sweet spot — high enough
   *  to keep the backend's vision worker pool busy, low enough that
   *  the browser doesn't run out of HTTP connections on a 200-file
   *  drop. */
  concurrency?: number;
  /** Called every time a slot's status changes — caller updates UI
   *  state from this. Receives the FULL slots array so React can
   *  diff it cleanly. */
  onProgress?: (slots: FileSlot[]) => void;
};

/**
 * Run uploads with bounded concurrency. Each file's status is
 * tracked independently; one failure doesn't abort the others.
 *
 * Returns when every slot is in a terminal state (done | failed).
 * The caller's onProgress callback runs after every transition so
 * the UI can render a live per-file progress list.
 */
export async function parallelUpload<T = unknown>(
  files: File[],
  uploadOne: (file: File) => Promise<T>,
  opts: ParallelUploadOptions = {},
): Promise<FileSlot[]> {
  const concurrency = Math.max(1, opts.concurrency ?? 4);
  const onProgress = opts.onProgress ?? (() => {});

  const slots: FileSlot[] = files.map((f, i) => ({
    key: `${i}:${f.name}:${f.size}`,
    file: f,
    status: "queued",
  }));

  // Emit initial state so the UI can render the queue immediately.
  onProgress([...slots]);

  let cursor = 0;

  async function worker(): Promise<void> {
    while (true) {
      const my = cursor++;
      if (my >= slots.length) return;
      const slot = slots[my];
      slot.status = "uploading";
      onProgress([...slots]);
      try {
        const result = await uploadOne(slot.file);
        slot.status = "done";
        slot.result = result;
      } catch (err) {
        slot.status = "failed";
        slot.error = err instanceof Error ? err.message : "Upload failed";
      }
      onProgress([...slots]);
    }
  }

  const workers: Promise<void>[] = [];
  for (let i = 0; i < Math.min(concurrency, slots.length); i++) {
    workers.push(worker());
  }
  await Promise.all(workers);
  return slots;
}
