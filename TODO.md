
# TODO

Open items from the security/performance review and the 2026-12-04 follow-up
review. Completed items were removed on 2026-12-05;
everything still here is open or partly done.

## Review follow-ups (2026-12-04)

Findings from the follow-up correctness, security, firmware, and UI review.
Fix workflow items in the live n8n workflow first, then update both local
copies and regenerate the committed templates with `export_template.py`.

### Correctness and reliability

- [ ] **Add failure monitoring (high).** *(partly done)* Handled HTTP failures become normal
  output, so error-execution retention does not reliably capture them. Add an
  n8n Error Trigger workflow, consecutive source/push failure counters and
  alerts, and a heartbeat/dead-man's-switch. Record the last successful push
  per display.
  *Done (live in n8n since 2026-12-05): per-source and per-display failure counters, last
  successful push per display, and a Health Alert node that emits alert and
  recovery items. Still open: connect a notifier to Health Alert, set up an
  Error Trigger workflow, and add an external heartbeat.*

### Python and template tooling

- [ ] **Small converter/exporter fixes (low).** *(partly done)* Make `convert_tiles.py` exit
  nonzero on any failed conversion and optionally on empty input; validate
  `size >= 1` and `mode` inside the library; print the actual output filename;
  consider alpha/background-aware cropping so white logo pixels are not
  treated as background. Avoid short coordinate substrings in the export leak
  check, and scrub or explicitly justify retained node/webhook identifiers.
  *Done except alpha/background-aware cropping, which changes every logo's
  output and needs a visual review first. The coordinate check is now
  numeric (within 0.01°); node ids are deterministic uuid5s, webhook ids and
  `errorWorkflow` are dropped.*

### Firmware, security, and UI

- [ ] **Test AWTRIX NG 1.3.0 before rollout.** The repo is tested on
  1.2.2/1.2.3; 1.3.0 is listed upstream with no breaking changes. Upgrade one
  clock first and verify data-URL icons, TC002 layouts, auth, push/clear,
  timekeeping, and rollback before updating the compatibility matrix.
- [ ] **Use firmware staleness support where available (medium).** Add
  `lifetimeMs` (for example 15 minutes with the five-minute re-push) and
  `lifetimeExpiry: "mark"` or `"remove"` so an n8n/network failure cannot leave
  an aircraft displayed forever. Verify support on the installed 1.2.x
  versions.
  *Not done: needs a test on the clocks first (an unsupported key could be ignored, or rejected). The workflow already force re-pushes every 5 minutes (`REPUSH_MS`), so `lifetimeMs: 900000` is safe to add once 1.2.x is confirmed to honour it.*
- [ ] **Polish scrolling and configurability (low).** On TC001 test `repeat: 1`
  or explicit scroll settings so long text finishes; consider colored
  callsign/route fragments. On TC002 verify long-route scrolling and consider
  full-width text when only the generic `00` icon exists. Move rotation
  radius, colors, duration, units, and display mode into validated Config
  fields.
- [ ] **Clean up matrix and stock-firmware paths (medium).** The local matrix
  push resets scrolling every 30s; dedupe payloads or reset only changed
  fields. The local `matrix64-setup` branch is legacy, ignores several current
  payload fields, and contains exact-looking location/device values: scrub it
  before publication and do not treat it as equivalent to the current combined
  workflow. The frozen stock-TC002 template still makes a second unbounded
  FR24 request and has no push dedupe; backport the newer design or keep a
  prominent legacy warning.
  *Partly done (2026-12-05): the matrix scroll reset is fixed in Mini Flightwall firmware 1.4.0 (a re-push only restarts lines that changed; not flashed yet); the stock template has a prominent legacy warning in the README. Still open: scrub the local `matrix64-setup` branch before publishing (a history rewrite, left for you).*
- [ ] **Reduce remaining secret/privacy exposure (medium).** Remove the unused
  OpenSky `clientId` / `clientSecret` copy from `.env` (checked 2026-12-04:
  no code reads it; only the exporter's leak check and the docs mention it).
  Error/manual executions can still retain location-bearing Config output, so
  keep execution pruning tight and restrict n8n access. Treat the unofficial
  FR24 endpoint as an optional, schema-validated dependency with its own
  failure alerting.
  *Not done: the unused `.env` OpenSky copy is left for you to remove once the OAuth2 credential is working in n8n (then rotate the secret, Security #1). The FR24 feed now has its own failure counter and Health Alert, and a both-feeds outage no longer clears the displays.*

## Security

### 1. Plaintext secrets in the workflow and execution history (high)
`n8n_aircraft_workflow.local.json` keeps `OPENSKY_CLIENT_SECRET`, `N8N_API_KEY`, `MISSING_ICON_TABLE_ID` and `N8N_URL` in the Config node. Config output is saved with every execution, so these are written to the n8n executions DB every 30s. `Get/Refresh OpenSky Token` also outputs `access_token`, which gets stored too.

- [ ] Verify `N8N_ENCRYPTION_KEY` is set and backed up.
- [ ] Rotate the OpenSky secret and the n8n API key after migrating.

### 4. Plain HTTP and unauthenticated LAN control (medium)
n8n is reached over plain HTTP on the LAN, and `Log Missing Icon` sends the API key in a header. The clocks and matrix accept unauthenticated `PUT /api/v1/apps/pushed/...` / `POST /api/display`.

- [ ] Firewall the clocks/matrix so only the n8n host can reach them.
- [ ] Use HTTPS or localhost for n8n.
- [ ] Enable AWTRIX auth (`authEnabled`; current NG docs confirm HTTP Basic Auth, verify on the installed 1.2.x versions) and add an n8n Basic Auth credential to every Push/Clear node. Basic Auth over HTTP does not replace the firewall/VLAN work.
- [ ] Put the IoT devices on a segmented VLAN.

## Performance

### 8. `sync_icons.py` I/O (low/medium)
- [ ] Reuse one HTTP session instead of opening a connection per request. (Not done: urllib has no session; the thread pool removes most of the cost.)

## Already verified as fine
- 30s trigger: the 0.15° radius makes a 0.09 sq° bbox, which costs 1 OpenSky credit per call. That's 2,880/day, under the 4,000 standard-user budget. A missing `secondsInterval` defaults to 30.
- OpenSky token caching with a 60s safety margin is correct.
- The optional lookups (adsbdb route, FR24, Lookup Icon) already have retry/onError.
- `.gitignore` covers `.env`, `*.local.json`, backups, logos and `.claude`.
- Committed templates use placeholders. No secrets were found in git history.
