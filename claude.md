# ExportGrafanaDashboardToPDF — Repo Context for Claude

This file is a complete mental model of the repo so future work doesn't require re-reading every file. Keep it updated when behavior changes.

## Purpose

A tool that exports Grafana v12 dashboards to high-quality PDFs using Puppeteer (headless Chromium). It runs a small Node/Express server that, on request, logs into Grafana, renders the dashboard headlessly, captures it as a PDF, and returns a URL to the file. A custom HTML/JS button can be injected into the Grafana UI so users can export directly from the dashboard.

## How this deployment is wired (this exploration)

- **Exporter** runs via `docker-compose.yml` here, container name `grafana-export-to-pdf`, published on host port **3001**.
- **Grafana** runs separately at `../GrphanaLocal/docker-compose.yaml` (`grafana/grafana-enterprise`, container name `grafana`, published on host **3000**). It sets `GF_PANELS_DISABLE_SANITIZE_HTML=true` (required for the injected button) and preinstalls `grafana-clock-panel`.
- Both containers join the **external** Docker network `grafana-shared-network` (alias `shared-net` in each compose). So from inside the exporter container, Grafana is reachable as `http://grafana:3000`, NOT `http://localhost:3000`.
- Current state: curl-based PDF generation works. The remaining problem area is the **injected Export-PDF button** in the Grafana UI.

## Three ways to trigger an export

1. **cURL** — `POST http://localhost:3001/generate-pdf` with `{ "url": "...", "from"?, "to"?, "pdfWidthPx"?, "pdfHeightPx"? }`.
2. **Shell script** — `docker exec -it grafana-export-to-pdf /usr/src/app/generate-pdf.sh GF_DASH_URL '<url>' [GF_FROM ... GF_TO ...]`.
3. **Injected HTML button** — paste `grafana-button.html` into a Grafana **Text panel** (markdown/HTML mode). This is the part still being worked on.

## Files

### `server.js` (Express server, port 3001)
- Reads `GRAFANA_USER`, `GRAFANA_PASSWORD`, `GRAFANA_SERVICE_ACCOUNT` from env; exits if user/password missing.
- `app.use(cors())` — allows browser calls from Grafana origin.
- Serves generated PDFs statically at `/output/<file>.pdf`.
- `GET /check-status` → `"Server is running"` (used by the button to confirm the server is alive).
- `POST /generate-pdf`:
  - Body: `{ url, from, to, pdfWidthPx, pdfHeightPx }`. `url` required (400 if missing).
  - Appends `from`/`to` to the URL query if provided and not already present.
  - Auth arg passed to the child: service account → `GRAFANA_PASSWORD` (Bearer token); otherwise → `GRAFANA_USER:GRAFANA_PASSWORD` (Basic).
  - `fork('grafana_pdf.js', [finalUrl, authString, --pdfWidthPx?, --pdfHeightPx?])`.
  - On child `message.success` → responds `{ pdfUrl: <protocol>://<host>/output/<basename> }`. The host is derived from the incoming request (`req.get('host')`), so the returned PDF URL points back at the exporter as the browser addressed it.
  - On failure → 500 with the error text.
  - **Host rewrite (added in this exploration):** if `GRAFANA_INTERNAL_URL` is set, the incoming dashboard URL's protocol+host are rewritten to it before rendering. This is because the browser sends `http://localhost:3000/...`, which is not resolvable from inside the container — it must be rewritten to `http://grafana:3000` (the service name on the shared network). Set via the exporter compose `environment` (defaults to `http://grafana:3000`).

### `grafana_pdf.js` (the Puppeteer workhorse, forked per request)
- Args: `url`, `auth_string`, optional `--pdfWidthPx=`, `--pdfHeightPx=`.
- Builds `Authorization` header: Bearer (service account) or Basic (base64 of `user:pass`).
- Pre-checks URL with `fetch` + auth header; errors if non-OK or content-type isn't `text/html` ("not a valid Grafana instance").
- If `FORCE_KIOSK_MODE=true`, appends `kiosk=1` to the URL (hides Grafana chrome).
- Launches headless Chromium at `PUPPETEER_EXECUTABLE_PATH` (`/usr/bin/chromium`) with `--no-sandbox` etc.
- Sets auth header on the page, viewport width = `PDF_WIDTH_PX` (default 1920), `deviceScaleFactor: 2`.
- Navigates with `waitUntil: ['networkidle0','domcontentloaded']`, timeout 120s.
- Filename: derived from dashboard/panel name + date range. Two modes:
  - `EXTRACT_DATE_AND_DASHBOARD_NAME_FROM_HTML_PANEL_ELEMENTS=true`: scrapes `#gfexp_display_actual_dashboard_title` and `#gfexp_display_actual_date` (rendered by the injected button HTML) for a friendly filename.
  - Otherwise: derives from URL path + `from`/`to` params; tries a single `h6` panel title.
- Detects login page (`a[href*="reset-email"]`) → throws "Login page detected. Check your credentials."
- Heavy DOM massaging for Grafana 12 compatibility: forces panel visibility, expands collapsed panels/rows (`EXPAND_COLLAPSED_PANELS`), optionally expands scrollable tables (`EXPAND_TABLES`), hides controls (`HIDE_DASHBOARD_CONTROLS`), forces reflow, then computes total content height via a priority list of selectors (newest: `#pageContent div[class*="canvas-wrapper-old"]`, `[data-testid="dashboard-grid"]`, `[data-testid="scrollbar-view"]`, etc.). Falls back to 1600px.
- Optional `CHECK_QUERIES_TO_COMPLETE` logic waits for panel/template queries to finish (off by default).
- Sets viewport to final height, `emulateMediaType('screen')`, injects `@page` size CSS, and calls `page.pdf()` with width/height in px, `printBackground: true`, zero margins.
- Output path: `./output/<DashboardName>_<date>[_<rand>].pdf`. Sends `{ success, path }` back to the parent via `process.send`.

### `grafana-button.html` (injected into a Grafana Text panel) — THE PROBLEM AREA
Single HTML blob with multiple `<script>`/`<style>`/`<div>` sections:
1. **Config IIFE** (lines ~3–64): guards against double-injection (`window.gfexpAlreadyInjected`); sets `window.gfexpPdfGenerationServerUrl = 'http://localhost:3001'` (line 7 — edit this to point at the exporter as the BROWSER sees it); sets language; defines `gfexpLangs` (fr/en) translation strings.
2. **Title/date display** (lines ~67–117): styled `#gfexp_display_container` with `#gfexp_display_actual_dashboard_title` (uses Grafana var `${__dashboard}`) and `#gfexp_display_actual_date` (formatted from `${__from}`/`${__to}`). Used by the HTML-scraping filename mode. Optional/removable.
3. **`#GFEXP_marker` div** (lines ~119–121): a hidden state holder. State is carried via `data-*` attributes: `data-gfexp-server-status` (checking/connected/failed), `data-gfexp-waiting`, `data-gfexp-pdf-url`, `data-gfexp-error`.
4. **Main script** (lines ~123–1031):
   - `waitForGFEXP_Marker()` polls until the marker exists, then sets up a `MutationObserver` on the marker that re-renders error/success/loading UI in the drawer whenever the `data-*` attributes change.
   - `window.checkStatus()` fetches `${serverUrl}/check-status` and sets `data-gfexp-server-status` to connected/failed. Called once on load.
   - **Injection hook (line ~270, the critical line):**
     `document.querySelector('div[data-testid*="new export button"], button[data-testid*="new export button"]')?.addEventListener('click', ...)`.
     This hooks Grafana's NATIVE export dropdown. When clicked, after a 50ms delay it finds the open dropdown menu `div[data-testid*="new export button menu"]` and, if not already present, injects a new menu item button (`data-testid="data-testid new export button export as pdf"`) labeled "Export as PDF".
   - Clicking that injected item builds a custom **drawer** (`.custom-export-drawer`) appended to `div.main-view`, containing: a "Lock time range" switch, a Theme radio group (current/dark/light), error/success containers, a **Generate PDF** button, and Cancel.
   - **Generate PDF click handler (line ~892):** reads theme + lockTimeRange, builds a filtered URL from `window.location.href` (keeps `orgId`, `var-*`, optionally `from`/`to`, sets `theme`), opens a new tab with a spinner, then `POST`s `{ url }` to `${serverUrl}/generate-pdf`. On success, redirects the new tab to `pdfUrl` and stores it on the marker; on error, shows the message.

   ⚠️ Note: the URL it POSTs is the browser's `window.location.href` (e.g. `http://localhost:3000/...`). The exporter container must be able to resolve that. On the shared network Grafana is `http://grafana:3000`, so `localhost:3000` from inside the container will fail — a common breakage. (The `fetch` pre-check in `grafana_pdf.js` would error before launching Chromium.)

### `docker-compose.yml` (exporter)
- `build: .`, container `grafana-export-to-pdf`, ports `${EXPORT_SERVER_PORT:-3001}:...`, mounts `./output` and `./debug`, env `PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium`. Joins external `grafana-shared-network` (as `shared-net`). `network_mode: host` is commented out.

### `Dockerfile`
- `node:20-slim` + Chromium + system libs + `jq`/`curl`. Installs deps, copies `grafana_pdf.js`, `server.js`, `.env`, `generate-pdf.sh`. `ENV PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium`. `CMD node server.js`. NOTE: `.env` is COPIED into the image at build time — changing `.env` requires a rebuild (or mounting it).

### `generate-pdf.sh`
- Shell wrapper run inside the container; parses `GF_*` args, builds JSON, curls `http://localhost:3001/generate-pdf`, prints the resulting `pdfUrl` via `jq`.

### `.env` (current values in this exploration)
- `GRAFANA_USER=admin`, `GRAFANA_PASSWORD=admin`, `GRAFANA_SERVICE_ACCOUNT=false`, `EXPORT_SERVER_PORT=3001`, `FORCE_KIOSK_MODE=true`, `HIDE_DASHBOARD_CONTROLS=true`, `EXPAND_COLLAPSED_PANELS=true`, `PDF_WIDTH_PX=1920`, `PDF_HEIGHT_PX=auto`, `CHECK_QUERIES_TO_COMPLETE=false`. (`.env.template` ships with `gfexp/gfexp`.)

### `package.json`
- Deps: `express@^5`, `cors`, `dotenv`, `node-fetch`, `puppeteer@^24`. Start: `node server.js`.

## Key environment variables (behavior switches)
- `GRAFANA_USER` / `GRAFANA_PASSWORD` / `GRAFANA_SERVICE_ACCOUNT` — auth the headless browser uses.
- `EXPORT_SERVER_PORT` — server port (default 3001).
- `FORCE_KIOSK_MODE` — append `kiosk=1` to render without Grafana chrome.
- `EXTRACT_DATE_AND_DASHBOARD_NAME_FROM_HTML_PANEL_ELEMENTS` — friendlier filenames via HTML scraping (needs the title/date block in the injected HTML).
- `HIDE_DASHBOARD_CONTROLS`, `EXPAND_COLLAPSED_PANELS`, `EXPAND_TABLES` — DOM massaging toggles.
- `PDF_WIDTH_PX`, `PDF_HEIGHT_PX` (`auto` = match content height).
- `CHECK_QUERIES_TO_COMPLETE` (+ its timeout/interval vars) — wait for queries before capture.
- `DEBUG_MODE` — dumps page HTML to `./debug` and logs browser console.

## Likely failure points for the injected button (quick reference)
1. **Selector mismatch:** the whole hook depends on `[data-testid*="new export button"]` existing in the running Grafana version. If Grafana's share/export menu uses different testids, the listener never attaches and no "Export as PDF" item appears.
2. **`disable_sanitize_html` not effective:** must be `true` (set in GrphanaLocal compose) AND the panel must be an HTML/Text panel; otherwise scripts are stripped.
3. **Server URL reachability (browser side):** `window.gfexpPdfGenerationServerUrl` must be reachable from the browser (host `localhost:3001` works here).
4. **Dashboard URL reachability (container side):** the URL POSTed is `window.location.href` (`localhost:3000`); the exporter container can't resolve that. FIXED via `GRAFANA_INTERNAL_URL` env (server.js rewrites host to `http://grafana:3000`). Symptom before fix: `Error during PDF generation: fetch failed`. Note: `window.gfexpPdfGenerationServerUrl` (browser→exporter) must stay `http://localhost:3001` — a Docker service name there would not resolve in the browser.
5. **CORS:** server enables CORS, so cross-origin fetch from Grafana to :3001 should be fine.
6. **Timing:** marker/observer setup is async; the dropdown injection runs 50ms after the native export button click.
