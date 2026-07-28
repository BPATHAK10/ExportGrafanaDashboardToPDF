# Grafana "Export Dashboard to PDF" — POC Findings & Learnings

**Author:** Biraj Bikram Pathak
**Date:** 2026-06-27
**Tool evaluated:** [arthur-mdn/ExportGrafanaDashboardToPDF](https://github.com/arthur-mdn/ExportGrafanaDashboardToPDF) (Puppeteer-based Grafana PDF exporter)
**Goal of POC:** Determine whether a "Export as PDF" capability can be added to an existing self-hosted Grafana, how much effort it takes, and whether the approach is viable for a larger production system with many existing dashboards.

---

## TL;DR (Executive Summary)

- **It works.** We successfully added an "Export as PDF" button into the native Grafana export dropdown and generated a full-dashboard PDF from a local Grafana + exporter running in Docker.
- **It is NOT a plugin.** It is a standalone Node.js + headless-Chromium (Puppeteer) **service**, plus a snippet of **HTML/JavaScript that is injected into a Grafana Text panel** to provide the button.
- **Setup is moderate**, not hard — most of the effort went into three integration gotchas (networking, drawer CSS, and where the button URL points), all now understood and documented.
- **The button approach has real production drawbacks**: it requires a **global, security-sensitive Grafana setting (`disable_sanitize_html=true`)**, it relies on **Grafana-version-specific DOM selectors** that can break on upgrade, and it must be **added per-dashboard**.
- **For production, the cleaner path** is to keep the exporter service but deliver the button via a **Grafana Library Panel** (add once, reuse everywhere) and/or **provision dashboards via the Grafana API/as-code**, OR to skip the injected button entirely and trigger exports via the API/a small external UI. Details below.
- Grafana version I used in the POC: `Grafana v13.1.0 (b309c9bb3b)`

---

## What we actually built in this POC

Two Docker Compose stacks on a shared Docker network:

1. **Grafana** (`grafana/grafana-enterprise`) on host port `3000`, with `GF_PANELS_DISABLE_SANITIZE_HTML=true`.
2. **The exporter** (`grafana-export-to-pdf`) on host port `3001` — an Express server that, on request, launches headless Chromium, logs into Grafana, renders the dashboard, and writes a PDF.

The button is HTML/JS pasted into a **Text panel** on the dashboard. When the user opens Grafana's export dropdown, the script injects an extra "Export as PDF" menu item; clicking it opens a drawer and POSTs the dashboard URL to the exporter.

### Issues we hit and fixed (these are the "learnings")

1. **The export drawer rendered broken (blurred, unclickable, stuck at the bottom).**
   - **Cause:** the drawer markup reused Grafana's auto-generated, *version-specific* CSS class names (e.g. `css-el6sfw`, `css-ask04q`). Those hashes differ between Grafana builds, so the layout CSS never applied; only a stray full-screen blur overlay applied, which swallowed all clicks.
   - **Fix:** added self-contained CSS targeting the stable custom classes (`.custom-export-drawer`, `.rc-drawer-*`) to position the drawer and disable the broken overlay.
   - **Learning:** any approach that copies Grafana's internal CSS/DOM class names is inherently fragile across versions.

2. **`Error during PDF generation: fetch failed`.**
   - **Cause:** the button sends `window.location.href` (the browser's `http://localhost:3000/...`). Inside the exporter container, `localhost:3000` is the container itself, not Grafana.
   - **Fix:** added a `GRAFANA_INTERNAL_URL` env var; the server rewrites the dashboard URL's host to the internal service name `http://grafana:3000` before rendering.
   - **Learning:** browser-facing URLs and container-facing URLs are different and must be handled separately.

3. **`net::ERR_NAME_NOT_RESOLVED` on `/check-status`.**
   - **Cause:** the browser-side server URL was set to a Docker service name (`grafana-export-to-pdf:3001`), which the browser (outside Docker) cannot resolve.
   - **Fix:** the browser-facing URL must be the host-published address, `http://localhost:3001` (in production, a real DNS hostname).
   - **Learning:** the *browser* talks to the exporter; it must use a publicly/host-reachable address, never an internal Docker name.

---

## Answers to the POC questions

### 1. How hard is it to set up?

**Moderate — a few hours for someone comfortable with Docker, not a turnkey install.** The components themselves are simple (a Docker container + a config file + pasting a snippet). The difficulty is entirely in the **integration details**, all of which we hit and solved in this POC:

- Getting the exporter container to reach Grafana (container networking / `GRAFANA_INTERNAL_URL`).
- Getting the browser to reach the exporter (host-reachable URL, CORS).
- The injected drawer's CSS being version-sensitive.
- Setting `disable_sanitize_html=true` and using a Text panel so the script isn't stripped.
- Providing valid Grafana credentials (or a service-account token) for the headless browser to log in.

Once these are understood (and now documented in `claude.md`), repeating the setup is quick. **Net assessment: low-to-moderate effort for a POC; the real cost is in productionizing it, not in getting a single demo working.**

### 2. Do we need to deploy it as a separate service? (And can we use one Compose file without an external network?)

**Yes, it is a separate service** — it is its own container running Node + Chromium. It cannot run "inside" Grafana.

**But it does not need to be a separate Compose project.** Your idea is correct and is the recommended simplification: **put Grafana and the exporter in the same `docker-compose.yml`.** When two services share a Compose file, Docker Compose creates a default network for them automatically and they can reach each other by service name (`grafana`, `grafana-export-to-pdf`) — so you can **drop the `external: true` shared network entirely**.

Recommended single-file shape:

```yaml
services:
  grafana:
    image: grafana/grafana-enterprise
    environment:
      - GF_PANELS_DISABLE_SANITIZE_HTML=true   # required for the injected button
    ports:
      - "3000:3000"

  grafana-export-to-pdf:
    build: ./ExportGrafanaDashboardToPDF
    environment:
      - GRAFANA_INTERNAL_URL=http://grafana:3000   # container-to-container
    ports:
      - "3001:3001"
    depends_on:
      - grafana
# No explicit network block needed — Compose's default network handles service-name DNS.
```

The only reason the original POC used an `external` network was because Grafana and the exporter lived in two independent Compose files. Merging them removes that need.

### 3. Is it a plugin?

**No.** This is an important point for the report. It is **not** a Grafana plugin and does not appear in Grafana's plugin catalog. There are two parts:

- A **standalone microservice** (Node.js + Puppeteer/Chromium) that does the actual rendering.
- A **front-end snippet** (HTML/JS) embedded in a dashboard **Text panel** that adds the button and calls the microservice.

Because it is not a plugin, it does not benefit from Grafana's plugin lifecycle, signing, sandboxing, or upgrade guarantees. It hooks into Grafana purely by **injecting JavaScript into the page** and **manipulating Grafana's DOM** — which is why it depends on `disable_sanitize_html` and on specific DOM selectors.

> For context: Grafana's *official* PDF export ("Reporting") exists only in **Grafana Enterprise / Cloud** as a paid feature. This tool is a free open-source workaround that mimics that capability for any Grafana.

### 4. Does it mess with any existing dashboards?

**The rendering service by itself: no.** The exporter only *reads* dashboards (it logs in and screenshots them); it does not modify dashboard definitions, data sources, or stored data. Running the container has no effect on existing dashboards.

**The injected button: minor, contained risk.**

- To show the button you **add a Text panel** to a dashboard, which is a change to that dashboard's JSON. It does not alter other panels.
- The **bigger systemic change** is the global setting **`GF_PANELS_DISABLE_SANITIZE_HTML=true`**. This is instance-wide and affects how **all** Text/HTML panels render. It disables Grafana's HTML sanitization, meaning any HTML/JS in any Text panel will now execute. That is a **security trade-off (potential XSS surface)**, not a corruption risk — but it touches the whole instance, not just one dashboard.
- The injected script runs on whatever dashboard contains the panel and manipulates the page DOM (adds a menu item + a drawer). It is scoped to the page session; it does not persist changes to other dashboards.

### 5. Will I have to add a Text panel + inject JS into every dashboard one by one? Can it be automated?

**With the stock approach: yes, the button must be present on each dashboard** (each dashboard needs the Text panel). Doing this manually across many dashboards is the main scalability pain point.

**It can absolutely be automated.** Options, from best to most brute-force:

1. **Grafana Library Panels (recommended).** Create the button as a **reusable Library Panel** once. Then adding it to a dashboard is a single "add existing library panel" action, and **editing the library panel updates it everywhere** at once. This dramatically reduces per-dashboard work and makes version upgrades manageable (fix the snippet in one place). Library panels can also be created/attached via the API.

2. **Grafana HTTP API script (good for bulk retrofit).** Write a script that:
   - `GET /api/search` to list all dashboards,
   - `GET /api/dashboards/uid/<uid>` to fetch each dashboard JSON,
   - programmatically insert the Text-panel JSON (or a library-panel reference) into the `panels` array,
   - `POST /api/dashboards/db` to save it back (with `overwrite: true`).

   This can retrofit hundreds of dashboards in one run. (Caveats: panel positioning/`gridPos`, and you'd want to tag/track which dashboards were modified so the operation is idempotent and reversible.)

3. **Dashboards-as-code / provisioning.** If dashboards are managed as JSON/Jsonnet/Terraform (Grafana provisioning, Grizzly, or the Terraform Grafana provider), bake the button panel (ideally the library-panel reference) into the templates so every dashboard gets it at deploy time.

> Note: even automated, options 1–3 still rely on `disable_sanitize_html` and the version-sensitive injected JS. See the next two sections for whether that is acceptable at scale.

### 6. Is this method feasible for a big production system?

**The *exporter service* is reasonably feasible. The *injected-button delivery mechanism* is questionable for production.** Breakdown:

**Feasible / acceptable:**

- The Puppeteer-based rendering service is a legitimate pattern (it's essentially what Grafana's own image renderer does). It can be containerized, scaled, and put behind auth.
- Exports can be triggered without the injected button at all — directly via the `POST /generate-pdf` API, a cron job, or a small separate web UI.

**Concerns at production scale:**

- **Security:** `disable_sanitize_html=true` is **instance-wide** and disables HTML sanitization for all Text panels — a real XSS risk in a multi-user/multi-tenant environment. Many security teams will not accept this.
- **Fragility across upgrades:** the button works by matching Grafana's internal DOM (`data-testid="...new export button..."`) and reusing Grafana's hashed CSS classes. We already saw the drawer break due to version-specific CSS. **A Grafana upgrade can silently break the button** (selector no longer matches → no button, or broken drawer). This is ongoing maintenance debt.
- **Credentials/auth:** the exporter logs into Grafana with stored credentials (admin or a service-account token). These must be secret-managed, least-privileged, and rotated.
- **Resource cost & concurrency:** each export launches a headless Chromium that loads the full dashboard and scrolls it to force rendering. This is **CPU/RAM heavy** and **slow** (seconds to tens of seconds per export). Under concurrent load you need multiple workers, a queue, timeouts, and limits — the stock single-process `fork()` server does not do this.
- **Reliability:** rendering correctness depends on panels finishing their queries; the tool has heuristics (scrolling, `CHECK_QUERIES_TO_COMPLETE`) but they are best-effort, not guaranteed.
- **Not a plugin:** no signing/sandboxing, no upstream support guarantees; it's a community tool you'd be maintaining yourself.

**Verdict:** Viable as an internal/best-effort capability for a controlled environment. For a large, security-conscious production system, treat the injected-button piece as the weak link and prefer the alternatives below. If budget allows, **Grafana Enterprise/Cloud Reporting** is the supported, no-DOM-hacking option and is worth costing out as a comparison.

### 7. Steps to deploy properly to production with many existing dashboards

A pragmatic, lower-risk rollout:

1. **Decide the trigger model first.**
   - **Option A (lowest risk): no injected button.** Deploy only the exporter service and trigger exports via its API from a small internal page, a "Reports" link, or scheduled jobs. This **avoids `disable_sanitize_html` entirely** and is the safest at scale.
   - **Option B: injected button via Library Panel** if in-dashboard UX is required and the security trade-off is accepted.

2. **Harden the exporter service.**
   - Run as a dedicated, horizontally-scalable service (multiple replicas) behind a reverse proxy with **TLS** and **authentication/authorization** (don't expose `/generate-pdf` openly — it can be abused to render arbitrary internal URLs / SSRF).
   - Add a **job queue + concurrency limits + timeouts** so heavy renders don't exhaust resources.
   - Use a **Grafana service account token** (not admin/password) scoped to read-only/Viewer, stored in a secrets manager.
   - Set resource requests/limits (Chromium is memory-hungry); consider an autoscaler.
   - Persist/clean up generated PDFs (the POC writes to a local `./output` volume; production needs object storage + retention/cleanup).

3. **If using the button (Option B):**
   - Convert the button HTML into **one Library Panel** so it's maintained in a single place.
   - **Pin/track your Grafana version** and re-test the button (selectors + drawer CSS) on every upgrade in staging before rolling out. Budget for periodic fixes.
   - Scope `disable_sanitize_html` risk: review who can edit Text panels; consider org/folder permissions.

4. **Bulk-attach to existing dashboards (automation).**
   - Use the **HTTP API script** (search → fetch → insert library-panel reference → save with `overwrite`) to retrofit all dashboards.
   - Make it **idempotent and reversible**: tag modified dashboards, and keep a backup export of every dashboard JSON before modifying (`GET /api/dashboards/uid/<uid>`), so you can roll back.
   - Test on a **non-production Grafana** first.

5. **Govern going forward.**
   - For new dashboards, bake the button (library-panel reference) into your **dashboards-as-code/provisioning** pipeline so it's added automatically.
   - Set up monitoring/synthetic checks that periodically run an export and alert if it fails (early warning that a Grafana upgrade broke it).

6. **Compare against the supported option.**
   - Before committing to maintaining this long-term, evaluate **Grafana Enterprise/Cloud Reporting** (native, supported PDF/scheduled reports). The build-vs-buy comparison should be part of the recommendation to management.

---

## Recommendation

For this POC's stated goal — *"is there a way to add Export-to-PDF to existing dashboards?"* — the answer is **yes, and we proved it end-to-end.** For a small, controlled, internal deployment, the stock approach (single merged Compose file, button via a Library Panel) is workable.

For a **large production system**, I recommend:

- Keep and **harden the Puppeteer exporter service** (auth, queue, scaling, service-account token, output storage).
- **Avoid the per-dashboard injected button if possible** (prefer API-triggered exports) to sidestep the `disable_sanitize_html` security exposure and the version-fragility maintenance burden.
- If the in-dashboard button is required, deliver it via a **single Library Panel** and **automate attachment via the Grafana API**, with staging re-tests on every Grafana upgrade.
- Cost-compare against **Grafana Enterprise/Cloud Reporting** as the supported alternative.

---

## Appendix: Recommended single merged `docker-compose.yml`

This is the consolidated, copy-pasteable Compose file that merges Grafana and the exporter into **one project**. It removes the need for the `external: true` shared network (Compose's default network gives service-name DNS automatically) and bakes in every fix we made during the POC.

```yaml
services:
  grafana:
    image: grafana/grafana-enterprise
    container_name: grafana
    restart: unless-stopped
    environment:
      # Required ONLY if you use the injected Text-panel button (security trade-off — see report).
      # Omit this line if you trigger exports via the API instead.
      - GF_PANELS_DISABLE_SANITIZE_HTML=true
      - GF_PLUGINS_PREINSTALL=grafana-clock-panel
    ports:
      - "3000:3000"
    volumes:
      - grafana_storage:/var/lib/grafana

  grafana-export-to-pdf:
    build: .                       # path to the exporter's Dockerfile (this repo)
    container_name: grafana-export-to-pdf
    restart: unless-stopped
    depends_on:
      - grafana
    environment:
      - PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium
      - EXPORT_SERVER_PORT=3001
      # Container-to-container address of Grafana. The browser sends localhost:3000 URLs,
      # which the server rewrites to this internal service name before rendering.
      - GRAFANA_INTERNAL_URL=http://grafana:3000
    ports:
      - "3001:3001"
    volumes:
      - ./output:/usr/src/app/output
      - ./debug:/usr/src/app/debug

volumes:
  grafana_storage: {}

# No `networks:` block needed. All services in one Compose file share a default
# network and resolve each other by service name (grafana, grafana-export-to-pdf).
```

**Notes / reminders tied to the POC fixes:**

- **Browser-facing URL** stays `http://localhost:3001` in the button snippet (`window.gfexpPdfGenerationServerUrl`) — in production this becomes the real public DNS hostname of the exporter, never a Docker service name.
- **Container-facing URL** is `GRAFANA_INTERNAL_URL=http://grafana:3000` — this is what fixed the `fetch failed` error.
- The exporter's **`.env`** still supplies Grafana credentials (`GRAFANA_USER`/`GRAFANA_PASSWORD` or a service-account token). The Dockerfile copies `.env` into the image at build time, so **changes to `.env` require a rebuild** (`docker compose up -d --build`) unless you mount it instead.
- If the directory layout differs (Grafana config lived in `../GrphanaLocal/` during the POC), adjust the `build:` path and volume paths accordingly.


## Problems
### HTML Sanitization disable
- How high of a security risk is it for production?
High. In the cybersecurity world, this specific vulnerability is called Stored Cross-Site Scripting (XSS), and turning off sanitization is generally considered a massive red flag by InfoSec teams.

Here is why it is so dangerous in a production system:

The Blast Radius is Global: The setting cannot be toggled for just one specific "safe" dashboard. When you set it to true in your docker-compose.yml, you are disabling the bouncer for every single text panel across the entire Grafana instance.

The Attack Vector: Anyone who has "Editor" permissions in Grafana can now write malicious JavaScript into a dashboard panel.

The Execution: If a bad actor (or a compromised employee account) hides a malicious script in a dashboard, that script will silently execute inside the browser of anyone who views that dashboard. If a Grafana Administrator views it, the script can instantly steal their session tokens, hijack their admin privileges, or redirect them to a phishing site.

### CSS styling issues due to version mismatch 
The Root Cause: React and CSS-in-JS
Modern web applications like Grafana are built using React and a styling method called "CSS-in-JS" (specifically a library called Emotion).

When Grafana's developers compile a new release, the build system automatically generates random, hashed CSS class names for almost every element on the screen. This is why you saw classes like css-el6sfw and css-ask04q in the drawer code during your POC.

The script you injected relies on hardcoding those exact hashes to make the new export button look identical to Grafana's native buttons, and to hook into Grafana's layout.

Why the 13.1.0 vs 13.0.2 Gap is a Problem
In semantic versioning (Major.Minor.Patch), moving from 13.0.2 to 13.1.0 is a minor release. For frontend applications, minor releases almost always involve recompiling the UI code, which means the build system generates entirely new CSS hashes.

Because you built and fixed the POC on v13.1.0 locally, the script is currently looking for v13.1.0's specific hashes. If you deploy that exact script to your v13.0.2 production environment right now, it will almost certainly break. To deploy this to production, you will need to open your v13.0.2 dashboard, right-click the Share menu, hit "Inspect Element," find the old CSS hashes that version uses, and update your script to match.