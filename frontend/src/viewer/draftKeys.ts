/** Lease-scoped `localStorage` key builder isolating file viewer recovery checkpoints per card. */

import type { StoredViewerState } from "./types";

type ViewerDraftIdentity = Pick<StoredViewerState, "scope" | "launch">;

const DRAFT_STORAGE_PREFIX = "rowside:viewer-draft:";

/**
 * Build `{ prefix, key }` scoped to team, user, file, exact message (or launch reference), and shared view ID.
 *
 * `prefix` matches all leases for the same message-backed card (or only
 * `reference` without message context) so newer checkpoints can be discovered
 * across reloads, while `key` isolates writes to `reference`.
 */
function draftStorageKeys(identity: ViewerDraftIdentity, reference: string): { prefix: string; key: string } {
  const { scope, launch } = identity;
  const message = launch?.message;
  const location = message ? ["message", message.channel_id, message.message_ts] : ["launch", reference];
  const prefix = `${DRAFT_STORAGE_PREFIX}v2:${JSON.stringify([
    scope.team_id,
    scope.user_id,
    scope.file_id,
    location,
    launch?.shared_view_id ?? null,
  ])}:`;
  return { prefix, key: `${prefix}${reference}` };
}

export { DRAFT_STORAGE_PREFIX, draftStorageKeys, type ViewerDraftIdentity };
