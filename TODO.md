# TODO

Open items from the security/performance review and the 2026-12-04 follow-up
review. Completed items were removed on 2026-12-05 and 2026-12-06 (failure
monitoring now emails Health Alert items and failed executions; the old
OpenSky keys are gone from `.env`). Everything still here is open or partly
done.

## Review follow-ups (2026-12-04)

Findings from the follow-up correctness, security, firmware, and UI review.
Fix workflow items in the live n8n workflow first, then update both local
copies and regenerate the committed templates with `export_template.py`.

### Firmware, security, and UI

- [ ] **Finish the AWTRIX NG 1.3.0 rollout.** *(partly done)* TC002 runs
  1.3.0 (checked 2026-12-06): the layout, data-URL icon, push/clear and
  `lifetimeMs` all work. Still open: TC001 is on 1.2.3 (and was offline on
  2026-12-06); upgrade it, then check its data-URL icon, timekeeping and
  rollback before calling both clocks 1.3.0 in the README.
- [ ] **Firmware staleness on TC001 (medium).** *(partly done)* TC002 has sent
  `lifetimeMs: 900000` with `lifetimeExpiry: "remove"` since 2026-12-06 (3x the
  5-minute `REPUSH_MS`), so it drops a stale aircraft by itself; tested with a
  60s throwaway app first. Still open: add the same to **Build Payload** for
  TC001 once it runs 1.3.0 (1.2.x may reject unknown keys with a 422; test
  first).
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
  *Partly done (2026-12-05): the matrix scroll reset is fixed in Mini Flightwall firmware 1.4.0 (a re-push only restarts lines that changed; on the matrix since 2026-12-05); the stock template has a prominent legacy warning in the README. Still open: scrub the local `matrix64-setup` branch before publishing (a history rewrite, left for you).*

## Security

### 1. Old secrets in the n8n execution history (high)
*Fixed in the workflow (checked 2026-12-06):* the Config node holds no secrets,
OpenSky uses the n8n OAuth2 credential, and the missing-icon log uses the
native Data Table node, so no API key or token is written to executions any
more. Older executions, saved every 30s before the change, still contain the
OpenSky client secret, the n8n API key and OpenSky access tokens.

- [ ] Verify `N8N_ENCRYPTION_KEY` is set and backed up.
- [ ] Rotate the OpenSky secret and the n8n API key (the old values are in past executions and the removed `.env` keys).

### 4. Plain HTTP and unauthenticated LAN control (medium)
*Concrete rules and the AWTRIX login steps are in README "Network hardening".
TC002 already uses a LAN NTP server; its AWTRIX login is off (checked 2026-12-05).*
n8n is reached over plain HTTP on the LAN (the API key used by `sync_icons.py` crosses it in a header). The clocks and matrix accept unauthenticated `PUT /api/v1/apps/pushed/...` / `POST /api/display`.

- [ ] Firewall the clocks/matrix so only the n8n host can reach them.
- [ ] Use HTTPS or localhost for n8n.
- [ ] Enable AWTRIX auth (`authEnabled`; current NG docs confirm HTTP Basic Auth, verify on the installed 1.2.x versions) and add an n8n Basic Auth credential to every Push/Clear node. Basic Auth over HTTP does not replace the firewall/VLAN work.
- [ ] Put the IoT devices on a segmented VLAN.

## Already verified as fine
- 30s trigger: the 0.15° radius makes a 0.09 sq° bbox, which costs 1 OpenSky credit per call. That's 2,880/day, under the 4,000 standard-user budget. A missing `secondsInterval` defaults to 30.
- OpenSky token caching with a 60s safety margin is correct.
- The optional lookups (adsbdb route, FR24, Lookup Icon) already have retry/onError.
- `.gitignore` covers `.env`, `*.local.json`, backups, logos and `.claude`.
- Committed templates use placeholders. No secrets were found in git history.
