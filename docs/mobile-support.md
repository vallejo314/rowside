# Mobile preview and testing

Rowside has a desktop Chromium preview and automated touch tests for file reading, saved/shared views, workbooks and database readers. The Pixel 11 Pro Chrome and Slack checks remain unaccepted until they are run on the phone. Desktop emulation is an approximation, as described in [Chrome's device-mode limitations](https://developer.chrome.com/docs/devtools/device-mode#limitations).

## Start beside an existing hosted demo

Run the Bash commands below in Git Bash on Windows, or Bash on Linux. Complete the [local setup](../README.md#local-development--testing) first. If a suitable local demo is already running, use its printed Vite URL and skip starting another one.

When `hosted-demo` already uses API port 8000, start a separate local file demo in another terminal:

```bash
ROWSIDE_DEMO_API_PORT=8001 \
ROWSIDE_DEMO_FRONTEND_PORT=5174 \
ROWSIDE_STATE_DIRECTORY=data/mobile-demo-state \
pixi run -e dev demo
```

This gives the local demo its own saved-view state and leaves the hosted pilot and its supervisor/tunnel in their existing terminals. In a second terminal, open the preview:

```bash
pixi run -e dev mobile-preview --mode connected --url http://127.0.0.1:5174
```

Use the **frontend** origin for `--url`, not API port 8001 or the public hosted origin. The CLI accepts only loopback HTTP(S) origins without a path, query or credentials. Its default is `http://127.0.0.1:5173`.

The local API selects its file at startup. Add `ROWSIDE_DEMO_FILE=data/example-workbook.xlsx` to the demo command to use the generated workbook. Preview scenarios do not change the file selected by a running API. In connected mode, the CLI prints the source filename before opening its browser.

Close the preview window or press Ctrl+C in the preview terminal to close its browser; the demo keeps running. Ctrl+C in the local `demo` terminal stops the API and Vite it started. The hosted pilot remains under its existing terminal.

## Connected and fixture modes

| Mode | Uses | What it establishes |
| --- | --- | --- |
| `connected` | The user-started local demo and its real API, workers and selected file | File/workbook reading, SQL, saved views and exports through the local backend |
| `fixture` (default) | Existing Vite plus synthetic responses installed in the preview's browser context | Reader presentation and scripted request handling; it does not execute SQL or persist edits |

Connected scenarios are `file` (the normal demo reader, including a workbook if selected at API startup) and `thread` (`/demo-thread`, for local shared-view replies):

```bash
pixi run -e dev mobile-preview --mode connected --scenario thread --url http://127.0.0.1:5174
```

Fixture scenarios are `file`, `shared-file`, `database`, `workbook`, `loading`, `query-error` and `session-expired`. They enter through the normal embedded reader with a synthetic ticket. Unmapped API actions and remote requests are blocked, so unsupported actions cannot fall through to a real API. Fixture mode needs Vite but no API, Slack account or database. If no frontend is running, start one in your terminal:

```bash
ROWSIDE_DEMO_FRONTEND_PORT=5174 pixi run -e dev python -m scripts.web_demo frontend
```

Then choose a fixture in another terminal:

```bash
pixi run -e dev mobile-preview --mode fixture --scenario database --profile narrow-stress --url http://127.0.0.1:5174
pixi run -e dev mobile-preview --list
```

The launcher does not start, stop or reconfigure servers. Each invocation creates a fresh browser context. Browser tests check orientation and state preservation by resizing the same session.

For a bounded headless readiness check, add `--smoke`. The default startup deadline is 15,000ms; `--timeout` accepts 1,000–60,000ms. Connected mode still makes the reader's normal real API requests. Fixture smoke runs write a synthetic PNG/JSON pair under ignored `.tools/mobile/preview/`; connected smoke runs do not capture screenshots.

```bash
pixi run -e dev mobile-preview --mode fixture --scenario workbook --url http://127.0.0.1:5174 --smoke --timeout 30000
```

## Automated checks and captures

```bash
pixi run -e dev check
pixi run -e dev mobile-test
pixi run -e dev mobile-test-all
ROWSIDE_MOBILE_CAPTURE_NAME=mobile-review pixi run -e dev mobile-baseline
```

`check` includes the two-profile mobile smoke suite, Python checks, disposable PostgreSQL and StarRocks integrations, frontend lint/format/build checks, unit tests and desktop Chromium tests. It requires Docker. `mobile-test` runs only the reader smoke journeys. `mobile-test-all` runs those same journeys from all five touch profiles; it does not repeat the unit or desktop suites. Both mobile commands use at most two browser workers. Some journeys resize during the test, so each profile describes the initial context.

The mobile commands and `mobile-baseline` own temporary test servers and browsers. They use synthetic HTTP responses and do not need a demo server, Slack or Docker. A file filter can narrow an investigation:

```bash
pixi run -e dev mobile-test-all src/grid/QueryGrid.mobile.browser.test.tsx
```

`mobile-baseline` captures light/dark file, database and workbook journeys across all six profiles. Screenshots and geometry/request metadata go under ignored `.tools/mobile/<capture-name>/`. Capture names allow lowercase letters, digits and hyphens. Use a new name to preserve earlier captures; reusing a name overwrites matching files. These are review artifacts, not pixel-perfect goldens. Keep generated evidence local and synthetic.

| Profile | CSS viewport | DPR | Input | Included in |
| --- | --- | --- | --- | --- |
| `android-reference` | 427×876 | 3 | Touch | Smoke, matrix, captures |
| `narrow-stress` | 320×568 | 3 | Touch | Smoke, matrix, captures |
| `phone-landscape` | 900×375 | 3 | Touch | Matrix, captures |
| `short-height-stress` | 427×480 | 3 | Touch | Matrix, captures |
| `touch-tablet` | 768×1024 | 2 | Touch | Matrix, captures |
| `desktop-control` | 1280×800 | 1 | Mouse | Captures; desktop tests run separately |

The Android reference uses Playwright's Pixel 10 Pro descriptor, not an exact Pixel 11 Pro model. The short-height profile is not a software-keyboard simulation. The touch tablet has no device-specific user agent and is not iPad acceptance. The preview supports every profile listed here.

## Phone and Slack checks

For physical Chrome, use the connected local demo. Following [Chrome's USB port-forwarding guide](https://developer.chrome.com/docs/devtools/remote-debugging/local-server#case-2-set-up-port-forwarding-through-usb-for-your-android-device), authorize the device and forward device port 5174 to `localhost:5174` on the workstation. Open `http://localhost:5174` in phone Chrome. Vite proxies the API, so only the frontend port needs forwarding. The user controls USB authorization and forwarding; the preview launcher does not configure them.

Browser-context fixtures are not transferred to the phone by port forwarding. Use the real local file/workbook demo for Chrome, and the [hosted Slack setup](../README.md#slack-app-setup-rowside-slack-manifest--rowside-doctor) for hosted file/database cards. Slack embeds require a public HTTPS endpoint and the existing framing/authentication configuration; see [Slack's embed requirements](https://docs.slack.dev/messaging/work-objects-embeds/#required-configurations). A desktop fixture preview does not establish Slack behavior.

Record Chrome and Slack acceptance separately, using synthetic data:

- [ ] Record actual Android, Chrome and Slack versions, portrait/landscape viewport metrics and text/zoom settings.
- [ ] Open file and workbook readers in Chrome, and file/database saved/shared cards in Slack. Check current/deleted views, source identity and permission/expiry recovery.
- [ ] Finger-pan to distant columns and later rows; sort/filter, switch Table/JSON and read complete long values and exact large integers.
- [ ] Show/hide the keyboard, rotate with drafts or a request pending, and verify Controls, close/retry actions and inputs remain reachable. Assess hardware Ctrl+Enter if used.
- [ ] Inspect and import a Table or typed A1 range, reopen a saved workbook selection, and Cancel a changed chooser without replacing the result.
- [ ] Copy an export link, use the manual selection fallback if blocked, paste into Chrome and verify the actual download. Regenerate an expired link; do not assume Slack downloads or popups work.
- [ ] Check browser controls expanding/collapsing, background/resume, increased text size/zoom and a basic TalkBack reading/control pass.

The Run button is the verified mobile action. Automated Ctrl+Enter did not invoke its binding under Android emulation; the desktop shortcut is tested. Physical keyboard/IME acceptance must resolve that behavior before a keyboard workaround is considered.

Export Query Result uses the last successful SQL result and current sorts/filters, not unexecuted SQL text. If only the download link expired, prepare the export again. If the SQL result expired, Run the query again.

## Validation record

Automated gate and touch matrix results updated December 16, 2026. Environment versions below were recorded November 16, 2026 and remain controlled by `pixi.lock` and `frontend/package-lock.json`.

| Component | Recorded version |
| --- | --- |
| OS | Windows 11 Home, 10.0.26200 |
| Pixi / Python / Node.js | 0.81.0 / 3.13.15 / 24.21.0 |
| Playwright / bundled Chromium | 1.64.1 / 156.0.8078.4 |
| Vitest / Playwright provider | 5.0.5 / 5.0.5 |
| React / React DOM | 19.3.0 / 19.3.0 |
| Mantine / AG Grid Community | 9.7.3 / 36.2.0 |
| React CodeMirror wrapper | 4.25.12 |

| Acceptance path | Status |
| --- | --- |
| Five-profile touch matrix | Passed 250 cases with synthetic responses |
| Six-profile captures | Passed 36 journeys (November 16, 2026); generated evidence remains local |
| Default full gate, including mobile smoke | Passed: 1,419 Python cases (three expected skips), both database integrations, 610 unit, 32 desktop and 100 mobile cases, plus static/build checks |
| Pixel 11 Pro Chrome | Full checklist not recorded; Android/Chrome versions and viewport metrics unrecorded |
| Pixel 11 Pro Slack | Live Slack framing, Source/Theme controls and edited SQL restoration confirmed on phone; Resume Result bookmarks, newly converted pickers and full checklist/version recording remain open |

Two initial Windows runs hit `WinError 10055` during asyncio loop creation in different tests. Both affected tests passed in isolation. Keep runner logs when investigating intermittent failures; an isolated pass does not establish a passing full gate.

Emulation, real backend checks and physical-client acceptance are separate evidence. Mobile client acceptance remains open until the phone checklist is completed or explicitly scoped as unaccepted.
