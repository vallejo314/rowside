type ViewerCredentials = { token: string; expires_at: number };
type ViewerLaunch = { token: string; source: "file" | "database" };

const OPEN_FAILED = "The viewer could not be opened. Reopen the Rowside card in Slack.";
const CONFIRM_FAILED = "The viewer session could not be confirmed. Try again.";

class LaunchError extends Error {
  constructor(
    message: string,
    readonly retryAt: number | null = null,
  ) {
    super(message);
  }
}

/** Retain a received bearer and share each attempt across concurrent callers. */
class LaunchExchange {
  private _attempt: Promise<ViewerLaunch> | null = null;
  private _credentials: ViewerCredentials | null = null;
  private _failure: LaunchError | null = null;

  constructor(private readonly _ticket: string) {}

  open(): Promise<ViewerLaunch> {
    return this._attempt ?? this._start();
  }

  /** Retry POSTs only after a known capacity refusal; reuse the bearer for retryable lookups. */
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
      if (response.status === 401)
        throw new LaunchError("The Slack viewer link expired. Reopen the Rowside card in Slack.");
      const body: unknown = await response.json().catch(() => null);
      if (response.status === 503 && _record(body) && body.code === "viewer_capacity")
        throw new LaunchError("Rowside is at capacity. Try opening the viewer again shortly.", _retryAt(response, 1));
      if (!response.ok || !_credentials(body)) throw new LaunchError(OPEN_FAILED);
      this._credentials = body;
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
    if (scope.kind === "database") return { token: this._credentials.token, source: "database" };
    if (scope.kind === undefined && _text(scope.file_id)) return { token: this._credentials.token, source: "file" };
    throw new LaunchError(CONFIRM_FAILED, Date.now());
  }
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
    value.expires_at > 0
  );
}

function _retryAt(response: Response, fallbackSeconds: number): number {
  const header = response.headers.get("Retry-After");
  const seconds = header !== null && /^\d{1,3}$/.test(header) ? Number(header) : fallbackSeconds;
  return Date.now() + seconds * 1000;
}

export { LaunchExchange, LaunchError, type ViewerLaunch };
