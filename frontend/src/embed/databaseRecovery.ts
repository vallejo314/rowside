/**
 * Lease-scoped `localStorage` recovery checkpoints for the database reader.
 *
 * Persists source selection, SQL drafts, and bounded result settings/bookmarks
 * without storing credentials or result rows, isolating keys per team, user,
 * exact card, writer instance, and lease reference.
 */

import type {
  DatabaseLaunch,
  DatabaseResource,
  DatabaseResultDefinition,
  DatabaseScope,
  RecoverableDatabaseResult,
  RecoveryRevision,
} from "../database/types";
import type { ViewerRecovery } from "../viewer/types";
import {
  MAX_SQL_CHARACTERS,
  validateJsonPosition,
  validateReaderPosition,
  validateResultSettings,
  validateSql,
} from "../viewer/validation";

type ResourceIdentity = Pick<DatabaseResource, "id" | "kind">;
type Checkpoint<T> = { revision: RecoveryRevision; value: T; observation?: number };
type StoredCheckpoint<T> = Checkpoint<T> & { expires_at: number };
type ReadValue<T> = (value: unknown) => { value: T } | null;
type Compare<T> = (left: Checkpoint<T>, right: Checkpoint<T>) => number;

const PREFIX = "rowside:database-recovery:v1:";
// Match a Slack timestamp with digits on both sides of the decimal point, as in `1700000000.123456`.
const SLACK_TIMESTAMP = /^[0-9]+\.[0-9]+$/;
// Match a launch reference with exactly 64 lowercase hexadecimal digits.
// For example, `0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef`.
const REFERENCE = /^[a-f0-9]{64}$/;
// Match a resource ID such as `demo-analytics` with 2 to 64 characters.
// It starts with a lowercase letter and continues with lowercase letters, digits, or hyphens.
const RESOURCE_ID = /^[a-z][a-z0-9-]{1,63}$/;
const MAX_RECORD_BYTES = 256 * 1024;
const WRITER = Math.random().toString(36);
let sequence = 0;
let writerSequence = 0;

/**
 * Create a scoped recovery store for a regular (non-shared) database reader card.
 *
 * Returns `null` when `scope`, `lease`, or `launch` is invalid, or when the
 * launch opens a shared view or pre-selected resource. Isolates keys by team,
 * user, exact message or launch card, writer instance, and lease reference.
 * Caps serialized result records at 256 KiB (storing an unavailable marker when
 * oversized) and ignores storage errors so the reader continues in memory.
 */
function createDatabaseRecovery(scope?: DatabaseScope, launch?: DatabaseLaunch, lease?: ViewerRecovery) {
  if (!scope?.team_id || !scope.user_id || !lease || !REFERENCE.test(lease.reference)) return null;
  if (
    !Number.isSafeInteger(lease.expires_at) ||
    lease.expires_at <= 0 ||
    launch?.launch?.shared_view_id !== null ||
    launch.resource_id != null ||
    launch.initial_view != null
  )
    return null;
  const message = launch.launch.message;
  if (
    message != null &&
    (typeof message.channel_id !== "string" ||
      !message.channel_id ||
      message.channel_id.length > 256 ||
      typeof message.message_ts !== "string" ||
      message.message_ts.length > 32 ||
      !SLACK_TIMESTAMP.test(message.message_ts))
  )
    return null;

  const card = message ? ["message", message.channel_id, message.message_ts] : ["launch", lease.reference];
  const prefix = `${PREFIX}${JSON.stringify([scope.team_id, scope.user_id, card, null])}:`;
  const selection = `${prefix}selection:`;
  const draft = (resource: ResourceIdentity) => `${prefix}draft:${databaseResourceKey(resource)}:`;
  const result = (resource: ResourceIdentity) => `${prefix}result:${databaseResourceKey(resource)}:`;
  // Each reader writes its own keys, even when two readers share a lease.
  const suffix = `${WRITER}.${++writerSequence}:${lease.reference}`;
  const readResult = (resource: ResourceIdentity) =>
    _readLatest(result(resource), _readResult, compareResultCheckpoints);
  const writeResult = (
    resource: ResourceIdentity,
    record: Checkpoint<RecoverableDatabaseResult>,
    previous = readResult(resource),
  ) => {
    _write(`${result(resource)}${suffix}`, lease, record, previous, compareResultCheckpoints, _serializeResult);
  };

  return {
    readSelection: () => _readLatest(selection, _readSource),
    writeSelection: (record: Checkpoint<ResourceIdentity | null>) => {
      const decoded = _readSource(record.value);
      if (decoded)
        _write(`${selection}${suffix}`, lease, { ...record, ...decoded }, _readLatest(selection, _readSource));
    },
    readDraft: (resource: ResourceIdentity) => _readLatest(draft(resource), _readDraft),
    writeDraft: (resource: ResourceIdentity, record: Checkpoint<string | null>) =>
      _write(
        `${draft(resource)}${suffix}`,
        lease,
        { ...record, value: (record.value?.length ?? 0) <= MAX_SQL_CHARACTERS ? record.value : null },
        _readLatest(draft(resource), _readDraft),
      ),
    readResult,
    writeResult,
    updateResult: (
      resource: ResourceIdentity,
      execution: RecoveryRevision,
      revision: RecoveryRevision,
      change: (definition: DatabaseResultDefinition) => DatabaseResultDefinition,
    ) => {
      const saved = readResult(resource);
      if (
        !saved?.value.definition ||
        compareRevisions(saved.value.execution, execution) !== 0 ||
        compareRevisions(saved.revision, revision) > 0
      )
        return;
      const definition = change(saved.value.definition);
      if (definition !== saved.value.definition) {
        // Several scroll reports can belong to one input revision.
        const observation = compareRevisions(saved.revision, revision) === 0 ? (saved.observation ?? 0) + 1 : 0;
        writeResult(resource, { revision, observation, value: { execution, definition } }, saved);
      }
    },
    isActive: () => _millisecondsUntilExpiry(lease.expires_at) > 0,
    millisecondsUntilExpiry: () => _millisecondsUntilExpiry(lease.expires_at),
    expire: () => _prune(prefix, lease.reference),
  };
}

/** Build a JSON key pairing a resource's `id` and engine `kind`. */
function databaseResourceKey(resource: ResourceIdentity): string {
  return JSON.stringify([resource.id, resource.kind]);
}

/** Mint a revision token (`at`, `sequence`, `writer`) with a monotonic per-writer sequence for ordering checkpoints. */
function recoveryRevision(): RecoveryRevision {
  return { at: Date.now(), sequence: ++sequence, writer: WRITER };
}

/** Remove expired or malformed database recovery records across all leases in `localStorage`. */
function pruneDatabaseRecovery(): void {
  _prune(PREFIX);
}

/** Compare two `RecoveryRevision` tokens by timestamp, writer ID, and sequence number. */
function compareRevisions(left: RecoveryRevision, right: RecoveryRevision): number {
  return left.at - right.at || left.writer.localeCompare(right.writer) || left.sequence - right.sequence;
}

/** Order two result checkpoints by execution revision first, then checkpoint revision and observation count. */
function compareResultCheckpoints(
  left: Checkpoint<RecoverableDatabaseResult>,
  right: Checkpoint<RecoverableDatabaseResult>,
): number {
  return compareRevisions(left.value.execution, right.value.execution) || _compareCheckpoint(left, right);
}

function _millisecondsUntilExpiry(expiresAtSeconds: number): number {
  return expiresAtSeconds * 1000 - Date.now();
}

function _write<T>(
  key: string,
  lease: ViewerRecovery,
  record: Checkpoint<T>,
  previous: StoredCheckpoint<T> | null,
  compare: Compare<T> = _compareCheckpoint,
  serialize: (record: StoredCheckpoint<T>) => string = JSON.stringify,
): void {
  if (_millisecondsUntilExpiry(lease.expires_at) <= 0) return;
  if (previous) {
    const order = compare(previous, record);
    if (order > 0 || (order === 0 && previous.expires_at >= lease.expires_at)) return;
  }
  try {
    localStorage.setItem(key, serialize({ ...record, expires_at: lease.expires_at }));
  } catch {
    // The current reader can continue with in-memory state.
  }
}

function _readLatest<T>(
  prefix: string,
  readValue: ReadValue<T>,
  compare: Compare<T> = _compareCheckpoint,
): StoredCheckpoint<T> | null {
  let newest: { key: string; record: StoredCheckpoint<T> } | null = null;
  try {
    for (let index = 0; index < localStorage.length; index++) {
      const key = localStorage.key(index);
      if (!key?.startsWith(prefix) || !REFERENCE.test(key.slice(key.lastIndexOf(":") + 1))) continue;
      const record = _read(localStorage.getItem(key), readValue);
      if (!record || _millisecondsUntilExpiry(record.expires_at) <= 0) continue;
      const order = newest
        ? compare(record, newest.record) ||
          record.expires_at - newest.record.expires_at ||
          key.localeCompare(newest.key)
        : 1;
      if (order > 0) newest = { key, record };
    }
  } catch {
    return null;
  }
  return newest?.record ?? null;
}

function _read<T>(raw: string | null, readValue: ReadValue<T>): StoredCheckpoint<T> | null {
  try {
    if (!raw || _tooLarge(raw)) return null;
    const entry: unknown = JSON.parse(raw);
    if (!_object(entry) || !_validRevision(entry.revision) || !_validNumber(entry.expires_at)) return null;
    const observation = entry.observation ?? 0;
    if (!_validNumber(observation)) return null;
    const decoded = readValue(entry.value);
    return decoded && { ...decoded, revision: entry.revision, expires_at: entry.expires_at, observation };
  } catch {
    return null;
  }
}

function _readResult(value: unknown): { value: RecoverableDatabaseResult } | null {
  if (!_object(value) || !_validRevision(value.execution)) return null;
  const fields = value.definition;
  if (fields === null) return { value: { execution: value.execution, definition: null } };
  if (!_object(fields) || typeof fields.sql !== "string" || (fields.mode !== "table" && fields.mode !== "json"))
    return null;
  const definition = fields as unknown as DatabaseResultDefinition;
  try {
    validateSql(definition.sql);
    validateResultSettings({ grid: definition.grid, columns: definition.columns });
    if (definition.tablePosition !== null) {
      if (!_object(definition.tablePosition)) return null;
      validateReaderPosition({ ...definition.tablePosition, page: 0 });
    }
    if (definition.jsonPosition !== null) validateJsonPosition(definition.jsonPosition);
    const page = definition.pagePosition;
    if (page !== null && (!Number.isFinite(page) || page < 0 || page > 1)) return null;
  } catch {
    return null;
  }
  return {
    value: {
      execution: value.execution,
      definition: {
        sql: definition.sql,
        grid: definition.grid,
        columns: definition.columns,
        mode: definition.mode,
        tablePosition: definition.tablePosition,
        jsonPosition: definition.jsonPosition,
        pagePosition: definition.pagePosition,
      },
    },
  };
}

function _compareCheckpoint<T>(left: Checkpoint<T>, right: Checkpoint<T>): number {
  return compareRevisions(left.revision, right.revision) || (left.observation ?? 0) - (right.observation ?? 0);
}

function _serializeResult(record: StoredCheckpoint<RecoverableDatabaseResult>): string {
  const unavailable = { execution: record.value.execution, definition: null };
  const value = _readResult(record.value)?.value ?? unavailable;
  const encoded = JSON.stringify({ ...record, value });
  return _tooLarge(encoded) ? JSON.stringify({ ...record, value: unavailable }) : encoded;
}

function _tooLarge(value: string): boolean {
  return value.length > MAX_RECORD_BYTES || new TextEncoder().encode(value).byteLength > MAX_RECORD_BYTES;
}

function _readDraft(value: unknown): { value: string | null } | null {
  return value === null || (typeof value === "string" && value.length <= MAX_SQL_CHARACTERS) ? { value } : null;
}

function _readSource(value: unknown): { value: ResourceIdentity | null } | null {
  if (value === null) return { value };
  if (
    !_object(value) ||
    typeof value.id !== "string" ||
    !RESOURCE_ID.test(value.id) ||
    (value.kind !== "postgres" && value.kind !== "starrocks")
  )
    return null;
  return { value: { id: value.id, kind: value.kind } };
}

function _prune(prefix: string, reference?: string): void {
  try {
    for (let index = localStorage.length - 1; index >= 0; index--) {
      const key = localStorage.key(index);
      if (!key?.startsWith(prefix) || (reference && !key.endsWith(`:${reference}`))) continue;
      const entry = _read(localStorage.getItem(key), (value) => ({ value }));
      if (!entry || _millisecondsUntilExpiry(entry.expires_at) <= 0) localStorage.removeItem(key);
    }
  } catch {
    // Storage may be unavailable in an embedded browser.
  }
}

function _validRevision(value: unknown): value is RecoveryRevision {
  return (
    _object(value) &&
    _validNumber(value.at) &&
    _validNumber(value.sequence) &&
    typeof value.writer === "string" &&
    value.writer.length > 0 &&
    value.writer.length <= 64
  );
}

function _object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function _validNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export {
  compareRevisions,
  compareResultCheckpoints,
  createDatabaseRecovery,
  databaseResourceKey,
  pruneDatabaseRecovery,
  recoveryRevision,
  type Checkpoint,
  type ResourceIdentity,
};
