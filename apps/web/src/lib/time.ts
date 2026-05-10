/**
 * Server-time parsing utilities.
 *
 * Backstory: our FastAPI/SQLAlchemy stack persists timestamps using
 * ``datetime.utcnow()`` — naive UTC. Pydantic then serializes those
 * values without a timezone suffix (``"2026-05-01T12:34:56"`` rather
 * than ``"2026-05-01T12:34:56Z"``). When the browser does
 * ``new Date(iso)`` on a tz-less string, it interprets the value as
 * **local time**, which is wrong: a Saudi user (UTC+3) would see the
 * elapsed clock inflated by ~3 hours, e.g. ``"212m elapsed"`` for a
 * review that actually started 21 minutes ago.
 *
 * ``parseServerTime`` normalises the input by appending a ``Z`` if no
 * timezone marker is present, then hands the corrected string to
 * ``new Date(...)``. Use this anywhere the UI calculates an elapsed
 * delta against a server timestamp.
 */
export function parseServerTime(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  // Already has a tz suffix? Trust it.
  // Matches "Z", "+05:30", "-08:00", "+0530" etc. at the end.
  const hasTz = /(Z|[+\-]\d{2}:?\d{2})$/.test(iso);
  const normalised = hasTz ? iso : `${iso}Z`;
  const d = new Date(normalised);
  return isNaN(d.getTime()) ? null : d;
}

/**
 * Compute milliseconds elapsed since a server-supplied timestamp.
 * Returns 0 if the input can't be parsed (defensive — a stuck timer
 * is better than NaN bleeding into the UI).
 */
export function elapsedSince(
  iso: string | null | undefined,
  nowMs: number = Date.now(),
): number {
  const d = parseServerTime(iso);
  if (!d) return 0;
  return Math.max(0, nowMs - d.getTime());
}
