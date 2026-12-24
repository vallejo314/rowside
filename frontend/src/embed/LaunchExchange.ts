/**
 * Embedded viewer launch ticket exchange and session-resume state machine.
 *
 * Exchanges a one-time Slack launch ticket for an in-memory bearer token, or
 * resumes an existing session by launch reference, then confirms scope via
 * `GET /api/viewer/session` and computes `Retry-After` backoff windows.
 */

import dayjs from "dayjs";
import type { ViewerRecovery } from "../viewer/types";
import type { DatabaseScope } from "../database/types";

type ViewerCredentials = { token: string; expires_at: number; launch_reference?: string };
type ViewerLaunch = { token: string; recovery?: ViewerRecovery } & (
  { source: "file" } | { source: "database"; scope: DatabaseScope }
);

const OPEN_FAILED = "The viewer could not be opened. Reopen the Rowside card in Slack.";
const CONFIRM_FAILED = "The viewer session could not be confirmed. Try again.";
const SESSION_UNAVAILABLE = "The viewer session expired or cannot be restored. Reopen the Rowside card in Slack.";
const LAUNCH_REFERENCE_PATTERN = /^[a-f0-9]{64}$/;

/** Launch failure carrying an optional `retryAt` epoch millisecond timestamp when retryable. */
class LaunchError extends Error {
  constructor(
    message: string,
    readonly retryAt: number | null = null,
  ) {
    super(message);
  }
}

/**
 * Deduplicated launch-ticket exchange and session confirmation controller.
 *
 * Shares one in-flight `open()` promise across concurrent callers. When a
 * ticket POST returns `401` and its SHA-256 digest matches the launch
 * `reference`, clears the spent ticket and falls back to
 * `POST /api/viewer/session/<reference>/resume`. Ticket POSTs are only
 * retryable on `503` (`viewer_capacity`), while session resume and confirmation
 * retry transient network or server errors without re-posting the ticket.
 */
class LaunchExchange {
  private _attempt: Promise<ViewerLaunch> | null = null;
  private _credentials: ViewerCredentials | null = null;
  private _failure: LaunchError | null = null;

  constructor(
    private _ticket: string | null,
    private readonly _reference: string | null = null,
  ) {}

  /** Start the launch exchange once, or return the active or settled attempt. */
  open(): Promise<ViewerLaunch> {
    return this._attempt ?? this._start();
  }

  /** Start a new attempt when the previous failure is retryable and `Date.now() >= retryAt`, else return `open()`. */
  retry(): Promise<ViewerLaunch> {
    const retryAt = this._failure?.retryAt;
    if (retryAt !== undefined && retryAt !== null && Date.now() >= retryAt) return this._start();
    return this.open();
  }

  private _start(): Promise<ViewerLaunch> {
    this._failure = null;
    this._attempt = this._open().catch((cause: unknown) => {
      const error = cause instanceof LaunchError ? cause : new LaunchError(OPEN_FAILED);
      this._failure = error;
      throw error;
    });
    return this._attempt;
  }

  private async _open(): Promise<ViewerLaunch> {
    if (!this._credentials) {
      this._credentials = await this._openCredentials();
    }

    let response: Response;
    try {
      response = await fetch("/api/viewer/session", {
        headers: { Authorization: `Bearer ${this._credentials.token}` },
      });
    } catch {
      throw new LaunchError(CONFIRM_FAILED, Date.now());
    }
    if (response.status === 401 || response.status === 403)
      throw new LaunchError("The viewer session expired or is unavailable. Reopen the Rowside card in Slack.");
    if (!response.ok) throw new LaunchError(CONFIRM_FAILED, _retryAt(response, 0));
    const scope: unknown = await response.json().catch(() => null);
    if (!_record(scope) || !_text(scope.team_id) || !_text(scope.user_id))
      throw new LaunchError(CONFIRM_FAILED, Date.now());
    const session = {
      token: this._credentials.token,
      ...(this._credentials.launch_reference
        ? { recovery: { reference: this._credentials.launch_reference, expires_at: this._credentials.expires_at } }
        : {}),
    };
    if (scope.kind === "database")
      return { ...session, source: "database", scope: { team_id: scope.team_id, user_id: scope.user_id } };
    if (scope.kind === undefined && _text(scope.file_id)) return { ...session, source: "file" };
    throw new LaunchError(CONFIRM_FAILED, Date.now());
  }

  private async _openCredentials(): Promise<ViewerCredentials> {
    if (this._ticket) {
      let response: Response;
      try {
        response = await fetch("/api/viewer/session", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ticket: this._ticket }),
        });
      } catch {
        throw new LaunchError(OPEN_FAILED);
      }
      if (response.status === 401) {
        if (!this._reference) throw new LaunchError("The Slack viewer link expired. Reopen the Rowside card in Slack.");
        if ((await _launchReference(this._ticket)) !== this._reference) throw new LaunchError(OPEN_FAILED);
        // Once rejected, retries recover the bound session instead of posting this ticket again.
        this._ticket = null;
        return this._resume();
      }
      const body: unknown = await response.json().catch(() => null);
      if (response.status === 503 && _record(body) && body.code === "viewer_capacity")
        throw new LaunchError("Rowside is at capacity. Try opening the viewer again shortly.", _retryAt(response, 1));
      if (!response.ok || !_credentials(body)) throw new LaunchError(OPEN_FAILED);
      if (this._reference && body.launch_reference !== this._reference) throw new LaunchError(OPEN_FAILED);
      return body;
    }
    return this._resume();
  }

  private async _resume(): Promise<ViewerCredentials> {
    if (!this._reference || !LAUNCH_REFERENCE_PATTERN.test(this._reference)) throw new LaunchError(OPEN_FAILED);
    let response: Response;
    try {
      response = await fetch(`/api/viewer/session/${this._reference}/resume`, { method: "POST" });
    } catch {
      throw new LaunchError(CONFIRM_FAILED, Date.now());
    }
    if (response.status >= 500 || response.status === 429) throw new LaunchError(CONFIRM_FAILED, _retryAt(response, 0));
    if (!response.ok) throw new LaunchError(SESSION_UNAVAILABLE);
    const body: unknown = await response.json().catch(() => null);
    if (!_credentials(body) || body.launch_reference !== this._reference) throw new LaunchError(OPEN_FAILED);
    return body;
  }
}

async function _launchReference(ticket: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(ticket));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function _record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function _text(value: unknown): value is string {
  return typeof value === "string" && value.length > 0;
}

function _credentials(value: unknown): value is ViewerCredentials {
  return (
    _record(value) &&
    _text(value.token) &&
    value.token.length <= 128 &&
    /^[\x21-\x7e]+$/.test(value.token) &&
    typeof value.expires_at === "number" &&
    Number.isSafeInteger(value.expires_at) &&
    value.expires_at > 0 &&
    (value.launch_reference === undefined ||
      (typeof value.launch_reference === "string" && LAUNCH_REFERENCE_PATTERN.test(value.launch_reference)))
  );
}

function _retryAt(response: Response, fallbackSeconds: number): number {
  const header = response.headers.get("Retry-After");
  const seconds = header !== null && /^\d{1,3}$/.test(header) ? Number(header) : fallbackSeconds;
  return dayjs(Date.now()).add(seconds, "second").valueOf();
}

export { LaunchExchange, LaunchError, type ViewerLaunch };
