# Ulanzi Feeder — AWTRIX Aircraft Overhead Display

Turns a Ulanzi Pixel Clock (**AWTRIX NG** firmware — the actively-maintained
successor to AWTRIX 3) into a live "what's flying over my house" display:
airline tail-logo icon on the left, flight number and origin-destination
route scrolling next to it. A Ulanzi **TC002** (52x16) works too, on AWTRIX NG
or on the stock Ulanzi firmware — see [n8n workflow](#n8n-workflow).

```
Schedule Trigger (n8n, every 30s)
  -> [OpenSky Network API, FlightRadar24 live feed] in parallel (bounding box around home coordinates)
  -> merge + de-duplicate -> pick nearest in-flight aircraft
  -> adsbdb.com (callsign -> route + airline), compared with the FR24 record already fetched
  -> trust whichever source is live/plausible
  -> PUT to AWTRIX NG pushed-app API (skipped when the payload hasn't changed)
```

> This repo targets **AWTRIX NG's `/api/v1/*` HTTP API**, not the older
> AWTRIX 3 `/api/custom` API (the one exception is the separate template for a
> TC002 on the stock Ulanzi firmware, whose own API also lives at `/api/custom`). If your clock is still on AWTRIX 3, either flash
> it to NG first (see below) or adapt the endpoints per the
> [AWTRIX 3 → NG migration guide](https://blueforcer.github.io/awtrix-ng/guides/migrating-from-awtrix3/).

## Hardware / firmware

**Supported firmware:** [AWTRIX NG](https://blueforcer.github.io/awtrix-ng/) — tested on a Ulanzi TC001
(classic ESP32, 4MB flash, AWTRIX NG 1.2.3) and a Ulanzi TC002 (AWTRIX NG 1.3.0,
installed with the [TC002 USB installer](https://blueforcer.github.io/awtrix-ng/tc002/getting-started/tc002/)).
The steps below are for the TC001.

### Web flasher (easiest, most boards)

1. https://blueforcer.github.io/awtrix-ng/getting-started/flashing/ — connect via
   USB-C in Chrome/Edge/Opera and follow the browser flasher.

### USB / esptool CLI (used for this project's TC001, and needed when the web
flasher isn't an option, e.g. no Chromium browser available)

```bash
pip install esptool
# Grab usb-awtrix-ng-<flashsize>.bin from usb-awtrix-ng.zip on the releases page:
# https://github.com/Blueforcer/awtrix-ng/releases
esptool --chip esp32 --port /dev/cu.usbserial-XXXX erase_flash
esptool --chip esp32 --port /dev/cu.usbserial-XXXX --baud 460800 write_flash 0x0 usb-awtrix-ng-4mb.bin
```

Match the flash-size suffix (`4mb`/`8mb`/`16mb`) to your board — check with
`esptool --port /dev/cu.usbserial-XXXX flash_id` if unsure. TC001 is 4MB.

### First boot (either method)

1. The clock broadcasts its own WiFi hotspot for first-time setup. Connect to
   it (from a phone is easiest) and hand it your home WiFi credentials.
2. Give it a static IP on your router/UniFi controller (this project uses
   `YOUR_CLOCK_IP` as a placeholder throughout).
3. Once it's on your network and confirmed working, block it from reaching the
   internet at your firewall/UniFi controller — everything here runs over the
   LAN. **Except time:** the clock's default NTP server is `pool.ntp.org`, so a
   full WAN block leaves it with a drifting or unset clock. Point it at a LAN
   NTP server (most routers/UniFi gateways run one) in the clock's time
   settings, or allow only UDP 123 to the NTP server you chose.
4. **Settings do not migrate from AWTRIX 3.** If you're moving an existing
   clock to NG, note your current settings (`GET /api/v1/settings` is the NG
   equivalent once flashed) before flashing and re-apply them via the web UI or
   `PATCH /api/v1/settings` afterward.

The clock's web UI lives at `http://<CLOCK_IP>` — apps and settings live there.

### Network hardening

The clocks and the matrix take unauthenticated HTTP pushes by default, and
n8n's API key travels in a header. On a LAN you share with other devices,
lock it down:

- **Put the displays on an IoT VLAN** (own SSID/subnet) and add firewall
  rules (UniFi: *Settings > Security > Traffic & Firewall Rules*, LAN In):
  1. allow `N8N_HOST` → `IOT_SUBNET` TCP 80 (the pushes);
  2. allow `ADMIN_PC` → `IOT_SUBNET` TCP 80 (web UIs, OTA, `deploy_web.py`);
  3. allow `IOT_SUBNET` → your LAN NTP/DNS server, UDP 123 / 53;
  4. block every other `LAN` → `IOT_SUBNET` and `IOT_SUBNET` → `LAN` (established/related return traffic stays allowed);
  5. block `IOT_SUBNET` → WAN, except: the matrix's daily timezone lookup
     (HTTPS to `api.ipify.org` and `timeapi.io`, or set a manual UTC offset in its
     Config tab and skip this), plus NTP if you have no LAN NTP server.
- **AWTRIX login** (NG): `PUT /api/v1/system` with
  `{"authEnabled":true,"authUser":"...","authPass":"..."}` applies at once,
  no reboot. Every request then needs HTTP Basic Auth, *including setup mode*:
  store the password before you switch it on (a lost one means a reflash).
  In n8n, create an **HTTP Basic Auth** credential and select it in every
  `Push to Clock*` / `Clear Clock*` node *before* enabling the login on the
  clock (the extra header is ignored until then). Basic Auth over plain HTTP
  only stops casual pushes; the VLAN rules are the real boundary.
- **n8n**: reach it over HTTPS (a reverse proxy with a LAN certificate) or
  from localhost. `sync_icons.py` refuses plain HTTP to a non-loopback host
  unless `.env` has `n8nAllowHttp=1`.
- **n8n encryption key**: credentials (OpenSky OAuth2, Basic Auth) are
  encrypted with `N8N_ENCRYPTION_KEY`, or with the key n8n generated in
  `~/.n8n/config` if that variable is unset. Check which one you have
  (`docker exec <n8n> printenv N8N_ENCRYPTION_KEY | wc -c`, or look for
  `encryptionKey` in `~/.n8n/config` inside the container's volume) and back it
  up with the database; neither is useful without the other.

### Backup, update and rollback

- **Before any firmware change, back up the settings:**
  `curl -s http://<CLOCK_IP>/api/v1/settings > clock-<name>-settings.json`
  (add `-u user:pass` if AWTRIX auth is on). The file contains your WiFi
  and auth secrets: keep it out of the repo (`*.json` backups belong in a
  private folder, `chmod 600`), never paste it anywhere.
- **Record what's installed:** the firmware version (shown in the web UI)
  and the SHA-256 of the image you flashed (`shasum -a 256 usb-awtrix-ng-4mb.bin`),
  and keep that exact image as your known-good recovery image.
- **Routine updates** go through AWTRIX NG's own update path (see the NG
  docs) — it keeps settings. `erase_flash` + `write_flash` above is for
  clean installs and recovery only: it wipes settings, which you then
  restore with `PATCH /api/v1/settings` from the backup.
- **Update one clock first** (this repo is tested on NG 1.2.3 on the TC001 and 1.3.0 on the TC002), check
  icons, the TC002 layout, push/clear and the time, then do the rest.
- **Rollback** = USB-flash the recorded known-good image (erase + write,
  as above) and restore the settings backup.
- **n8n:** back up the n8n database *and* `N8N_ENCRYPTION_KEY` together —
  credentials (the OpenSky OAuth2 client, the n8n API key) are encrypted
  with that key and can't be restored without it. Test a restore once
  (e.g. into a throwaway container) before you need it.

## Icon pipeline

No display stores icons. Every push carries the airline logo inline as
base64: AWTRIX NG's `icon` field accepts base64 JPEG/GIF in place of an icon
ID (a TC002 gets it as a data URL in a layout icon box on AWTRIX NG, or in
`image[]` on the stock firmware), and the 64x64 matrix takes raw
pixels as `iconData`. The logos live in an n8n
data table instead, so adding an airline never runs into the clock's
filesystem limit (LittleFS allocates a block per file, so a 4MB board filled
up at ~347 tiny icons) and never touches the workflow.

```
TailFin/tailfin/ -> source tail-logo images, e.g. SQ.webp (IATA) or ASY.webp (ICAO-only operator)
   |
   v  sync_icons.py  (uses convert_tiles.convert())
n8n data table `airline_icons` -> one row per logo:
     code | icao | iata | name               | icon8       | icon16      | icon24
     sq   | sia  | sq   | Singapore Airlines | R0lGOD...   | R0lGOD...   | (1536 chars)
   |
   v  Lookup Icon node (every run)
Build Payload -> TC001 `icon` = icon8
Build Payload TC002 -> data:image/gif;base64,icon16 (layout icon box on AWTRIX NG, `image[].data` on stock firmware)
Build Payload (Matrix64) -> `iconData` = icon24 (plus `icon` = <code>_logo for firmware that looks icons up by name)
```

| Column | Format | Used by |
|---|---|---|
| `code` | logo code = TailFin filename, lowercased (`sq`, `asy`, `00`) | row key |
| `icao` | ICAO designator of the airline the logo shows, lowercase; unique; blank if unsure | lookup key 1 |
| `iata` | IATA code; blank for `00` and ICAO-named logos | lookup key 2 |
| `name` | airline name | informational |
| `icon8` | 8x8 GIF, base64 (~230 chars) | TC001 |
| `icon16` | 16x16 GIF, base64 (~300-800 chars) | TC002 |
| `icon24` | 24x24 raw little-endian RGB565, base64 (1152 bytes = 1536 chars) — same bytes as Mini Flightwall's `icons/<code>_logo.bin` | 64x64 matrix |

All three sizes come from the same `convert_tiles.convert()` crop and
quantize; `icon24` is that GIF unpacked to RGB565 because the matrix firmware
has no image decoder.

```
```

**Which logo:** the lookup key is the airline's **ICAO designator** — the
3-letter code filed in the ATC callsign (SIA, QTR, ASY), taken from FR24's
live feed (field 18 of each aircraft record) or adsbdb's `airline.icao`.
adsbdb's own `airline.iata` is the second key, for the few logos with no known
ICAO code, and the `00` row (generic blank tail) is the fallback. **Lookup
Icon** fetches all three candidates in one query and the payload nodes pick in
that order. Nothing is derived by slicing a flight number: FR24 puts the bare
callsign in its flight-number field for military/private traffic, so `ASY102`
(RAAF) used to become `as` and show Alaska Airlines. `icao` must be unique
across rows (`sync_icons.py` enforces it); leave it blank rather than guess —
a wrong designator shows the wrong logo, a blank one just falls through to
IATA or the generic tail.

Both clocks run AWTRIX NG 1.2.x or later and get the icon as a data URL:
`data:image/gif;base64,<icon8>` on the TC001. 1.2.x rejects bare base64 with
422 `invalid icon`. (1.1.2 was the other way round: it decoded the whole
string as base64, so the prefix corrupted the icon and it was silently dropped.
The TC001 broke on the 1.2.3 update until Build Payload switched to the data URL.)
The TC002 gets a 52x16 `layout` (logo box on the left, callsign over route)
rather than a plain text/icon payload, which it would draw at double size on
a 26x8 grid.

GIF rather than JPEG because at 8x8 JPEG compression smears colours across
neighbouring pixels; the GIFs are lossless, palette-quantized without
dithering, and ~100-400 bytes each — well inside NG's 8192-byte request limit.

### Adding or updating an airline

Drop the logo into `../TailFin/tailfin/` — `<IATA>.webp`, or `<ICAO>.webp`
for an operator with no IATA code — then:

```bash
python3 -m venv venv && venv/bin/pip install -r requirements.txt
venv/bin/python sync_icons.py --dry-run                              # lists new logos
venv/bin/python sync_icons.py --icao zz=ZZA --name "zz=Zed Air"      # convert + insert rows
```

`sync_icons.py` only ever writes rows to the `airline_icons` table — it never
touches the workflow, so there's nothing to publish or re-import afterwards.

- **What it converts:** all three sizes (`icon8`, `icon16`, `icon24`) for
  logos in TailFin that aren't in the table yet, plus any icon column that's
  empty on an existing row, so a newly added size column backfills on its
  own (~2s per size from the ~3000px sources, run in parallel across cores).
- **Options:**
  - `--codes sq,tr` — re-convert logos you've replaced in TailFin
  - `--icao CODE=ICAO` / `--name CODE=NAME` — fix an existing row's mapping
    without converting anything (or edit the row in the n8n UI:
    *Data tables → airline_icons*). `--icao CODE=` clears it. Codes typed in
    capitals there never match a flight; the next run lowercases them.
  - `--all` — re-convert every logo, e.g. after changing `convert_tiles.py`
  - `--mode fin|tight`, `--input DIR` — crop mode / source folder
  - `--dry-run` — report what would change, write nothing
- **Defaults for a new row:** a 2-letter filename becomes `iata`, a 3-letter
  one becomes `icao`; anything else (the ICAO for an IATA-named logo, the
  name) comes from `--icao` / `--name`.
- **Safety checks:** it finds the table by name (no hard-coded id), refuses to
  give two logos the same ICAO designator (e.g. it caught UPS appearing as
  both `5x` and `ups` — `5x` keeps only its IATA key), and after every write
  re-reads the table and fails if any row doesn't match what it wrote.
- **Backup:** after each write it exports the whole table to
  `airline_icons.backup.json`. That file is gitignored, because the logos are
  third-party trademarks.
- **Requirements:** `.env` (see below), `venv` from `requirements.txt` (pinned
  Pillow + numpy; run `pip-audit -r requirements.txt` now and then), and
  `00.webp` (generic blank tail) in TailFin. In the live workflow, airlines
  that fall back to it are logged to the `missing_tailfin` data table (a
  local debugging aid, not in the templates), so that's the to-do list for
  new logos. Every run except `--dry-run` also removes the `missing_tailfin` rows the
  table now has a logo for (`--dry-run` lists them). A row only counts as
  covered by a match Lookup Icon would actually make: its IATA code, or an
  ICAO designator the feeds reported. When the logged `icao` is just the
  callsign's prefix (the workflow's fallback when no feed reported an ICAO),
  a logo with that ICAO isn't enough, so the row stays and is listed for you
  to check by hand.
- **From TailFin:** the `tailfin-sync` skill in the TailFin repo
  (`TailFin/.claude/skills/tailfin-sync/SKILL.md`) runs this whole flow for
  logos dropped into `TailFin/new_tailfin/`. It identifies each airline's
  ICAO code, uploads the matrix's R2 tiles, moves the sources into
  `tailfin/` and runs this script.

### `convert_tiles.py`

The converter behind the pipeline (also runnable standalone to write GIF
files for inspection):

- **Smart Emblem Focus**: Detects the actual logo mark inside the tailfin (birds, cranes, flags, symbols) and crops tightly around it so emblem details fill 6x6 or 7x7 of the 8x8 matrix instead of 2x2.
- **Aspect Ratio & Centering**: Fits logos proportionally and centers them on a black canvas.
- **Multi-Stage Downscaling**: Uses unsharp masking and two-pass reduction to maintain sharp contrast boundaries.
- **No-Dithering Quantization**: Saves as clean solid-pixel indexed GIFs without Floyd-Steinberg dot-matrix noise.
- **Crop once, render per size**: `prepare()` does the expensive crop on the
  ~3000px source once; `render()` turns it into each icon size. The alpha
  erosion is a separable numpy min filter, byte-identical to PIL's
  `MinFilter` but ~15x faster, so a new logo converts in well under a second.

```bash
venv/bin/python convert_tiles.py --input ../TailFin/tailfin --output /tmp/icons            # 8x8, emblem mode
venv/bin/python convert_tiles.py --input ../TailFin/tailfin --output /tmp/icons --size 16  # TC002 size
```

It exits nonzero if any logo fails to convert, or if the input folder has no
`.webp` files (pass `--allow-empty` to accept that).

## n8n workflow

There's one importable template per clock, each containing only that clock's
nodes and Config fields:

| Template | For |
|---|---|
| `n8n_tc001_aircraft_workflow.json` | TC001 on AWTRIX NG |
| `n8n_tc002_aircraft_workflow.json` | TC002 on AWTRIX NG 1.3.0+ (recommended): a 52x16 `layout`, logo box on the left, callsign over route. Sends `lifetimeMs` (15 min), so the clock drops a stale aircraft by itself if n8n stops; on 1.2.x, if pushes fail with 422, delete `lifetimeMs`/`lifetimeExpiry` from **Build Payload TC002** |
| `n8n_tc002_ulanzi_firmware_aircraft_workflow.json` | TC002 on the stock Ulanzi firmware: `POST /api/custom?name=adsb`, see `TC002-PUSH-NOTES.md` |

> **Legacy:** the stock-firmware template is a frozen copy from before the
> author's TC002 moved to AWTRIX NG. It is not regenerated by
> `export_template.py` and no longer tested against a live clock, but it
> worked as shipped. It has had only the security and timeout changes
> (OpenSky credential, execution settings, HTTP timeouts). It still lacks
> everything since: the single FR24 fetch (it makes a second, unbounded FR24
> request per cycle), push dedupe, the altitude/route/icon fixes, the
> upstream-outage handling and Health Alert. Prefer AWTRIX NG; if you must
> stay on stock firmware, treat this template as a starting point, not a
> current equivalent of the others.

The 64x64 matrix has its own template in the Mini Flightwall repo. Have more
than one display? Import one template and copy the other clock's
**Build Payload / Push / Clear** nodes across, or better, run a single
combined workflow like the live one described under *Workflow copies* below.
Separate workflows would each poll OpenSky, eating into its ~4000
credits/day.

To set one up on a fresh n8n:

1. **Import from File**, then fill in the placeholders in the first **Config**
   node (table below).
2. Create an **OAuth2 API** credential named `OpenSky API`: Grant Type
   *Client Credentials*, Access Token URL
   `https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token`,
   your OpenSky client id/secret (Account Settings -> API Client),
   Authentication *Send credentials in body*, and Allowed HTTP Request Domains
   limited to `opensky-network.org`. Select it in **Fetch Nearby States**. n8n
   fetches, caches and refreshes the token itself, encrypted, so the secret
   never appears in the workflow or its executions.
3. Create an n8n public-API key and put it in `.env` with `n8nurl` (see
   *`.env`* below).
4. Run `venv/bin/python sync_icons.py`. It creates the `airline_icons` data
   table if it doesn't exist, loads every logo from TailFin, and prints the
   table id. Select that table in the **Lookup Icon** node.
5. Activate the workflow.

Config fields:

| Field | What it is |
|---|---|
| `HOME_LAT` / `HOME_LON` | Your coordinates — used as the center of the aircraft search radius |
| `RADIUS_DEG` | Bounding-box half-width in degrees (`0.15` ≈ 15km) |
| `BEARING_MIN_DEG` / `BEARING_MAX_DEG` | Optional viewing window: only aircraft whose bearing from home is between these (clockwise from min, so `300`/`60` wraps through north) are shown. `0`/`360` (the default) turns it off. Applies to every display; emergency squawks ignore it |
| `ROTATION_RADIUS_KM` | Aircraft this close take turns on the display (default `8`, 0.5 to 50); if none is, the closest one is shown |
| `FLIGHT_COLOR` / `ROUTE_COLOR` | Text colors on TC001 and TC002, as `#RRGGBB` (default `#FFFFFF` / `#3EE08A`) |
| `CLOCK_DURATION_S` / `CLOCK2_DURATION_S` | Seconds the aircraft stays up in the TC001 / TC002 app rotation (default `5` / `10`, 1 to 300) |
| `CLOCK_IP` | TC001 (AWTRIX NG) static IP |
| `CLOCK2_IP` | TC002 static IP |
| `MATRIX_IP` | 64x64 matrix (Mini Flightwall) static IP |

An invalid display setting falls back to its default.

Each template only has the fields its clock uses (`CLOCK_IP` *or*
`CLOCK2_IP`); `MATRIX_IP` isn't in either. No secrets live in Config: OpenSky
is an n8n credential (step 2) and **Log Missing Icon** is a native Data Table
node that finds `missing_tailfin` by name.

Workflow settings (carried in the templates): `saveDataSuccessExecution:
none` and `saveExecutionProgress: false`, because at 2,880 runs/day stored
successful runs are tens of MB/day; failed runs are still saved in full.
Set `saveDataSuccessExecution` to `all` temporarily when you need to inspect
a working run. n8n runs the nodes one after another, so the HTTP timeouts
add up: 5s per position feed, 4s for each adsbdb lookup, 2s per clock push
and 3s for the matrix stay under `executionTimeout: 28`, so a slow run is cut
off before the next poll starts 30s later. Nothing retries within a run: the
next poll is the retry. The feeds and the display pushes/clears continue on
error so one offline source or display doesn't stop the others.
`availableInMCP` is `false`. Also set `N8N_ENCRYPTION_KEY` (and back it up)
and keep execution pruning on (`EXECUTIONS_DATA_PRUNE`, the default).

To reuse this for a second location (a second home, a different feeder site):
duplicate the workflow and change only the Config values — nothing else needs
editing. The `airline_icons` data table is shared; **Lookup Icon** refers to
it by id, so re-select the table there if you import into another n8n.

### Workflow copies — keep them in sync

The live n8n workflow is **one combined workflow** that drives all three
displays (TC001, TC002 and the Mini Flightwall 64x64 matrix) from a single
poll. It exists in these places:

| Where | What it is |
|---|---|
| **n8n** (workflow id = `n8nworkflow` in `.env`) | **The source of truth** — what actually runs every 30s |
| `n8n_aircraft_workflow.local.json` (this repo) | Local copy with the real Config — gitignored |
| `../Mini Flightwall/matrix64_aircraft_workflow.local.json` | Same local copy, kept in the matrix repo — gitignored there too. **Must be byte-identical to the one above** |
| `n8n_tc001_aircraft_workflow.json`, `n8n_tc002_aircraft_workflow.json` (committed) | Per-clock templates for others to import, generated from the local copy by `export_template.py`. Regenerate them whenever the live workflow changes (step 4 below) |

Check that the local copies match each other and live n8n (this reuses
`sync_icons.py`'s `.env` handling, so it accepts `n8nurl` with or without a
scheme, refuses plain HTTP to a non-local host unless `n8nAllowHttp=1`, and
never follows a redirect with the API key):

```bash
cmp n8n_aircraft_workflow.local.json "../Mini Flightwall/matrix64_aircraft_workflow.local.json" && echo "local copies identical"
venv/bin/python - <<'PY'
import json
from sync_icons import api
env = dict(l.strip().split('=', 1) for l in open('.env') if '=' in l and not l.startswith('#'))
workflow_id = env['n8nworkflow'].strip().strip('\'"')
live = api("GET", f"/workflows/{workflow_id}")
live = {k: live[k] for k in ("name", "nodes", "connections", "settings")}
print("matches live n8n:", json.load(open('n8n_aircraft_workflow.local.json')) == live)
PY
```

**Changing the workflow:**

1. Start from the **live** workflow — edit it in the n8n UI, or
   `GET /api/v1/workflows/{id}`, change it, and `PUT` it back with only
   `name`, `nodes`, `connections`, `settings` (plus `staticData` if you need
   to change it).
   An active workflow is re-published automatically on `PUT`.
2. Never `PUT` a local file without first confirming it still matches live:
   edits made in the n8n UI aren't in the local files, and pushing a stale
   copy silently reverts them (this nearly lost the Scoot airline-name
   override once).
3. Afterwards write the live workflow back to **both** `.local.json` files
   (same JSON, 4-space indent) and re-run the check above.
4. Regenerate the committed templates: `venv/bin/python export_template.py`.
   For each clock it:
   - **prunes** the combined workflow down to that clock: removes the other
     displays' nodes, the live-only missing-icon debug log
     (`LIVE_ONLY_NODES`), and every Config field nothing reads any more. In
     the TC001 template, Build Payload returns the clock payload directly:
     the live `{ payload, iconCode }` wrapper only exists for the log. That
     edit is an exact-match rule (`TEMPLATE_EDITS`) that stops the export if
     the live code changes.
   - **checks for dead or broken wiring**: a reference to a removed node, a
     connection to or from a missing node (any connection type, not only
     `main`), a node unreachable from the trigger, or a Config field that's
     unused or missing. Config reads must be
     `$('Config (edit per location)').first().json.FIELD` (or `['FIELD']`),
     an alias used only as `cfg.FIELD`, or a destructuring
     `const { A, B } = ...json`; any other mention of the Config node stops
     the export rather than risk pruning a field that's really used.
   - **scrubs** every value that's specific to your location or instance
     (coordinates, device IPs, credential ids, the id of any Data Table node
     not selected by name) into a placeholder, replaces node ids with stable
     ones derived from the template and node name, drops webhook ids and
     instance-specific settings (e.g. `errorWorkflow`), and sets the trigger's
     `secondsInterval: 30` explicitly.
   - **refuses to write either template** if any check fails for either
     one, or if any real value from the local Config or `.env` still appears
     anywhere in the output. Home coordinates are compared numerically: any
     number within 0.01° of them counts as a leak, however it's formatted.

   If you add a node that belongs to one display, list it in
   `DISPLAY_NODES`. If you add a Config field, give it a placeholder rule.
   The script stops on unknown Config fields rather than guessing.
   Nodes shared by all displays are copied unchanged, so a few fields only
   the matrix reads (e.g. `speedKt`, `fr24AircraftType` in Nearest
   Aircraft) are still computed in the clock templates.

Icon/logo changes never need a workflow change — they go into the
`airline_icons` data table via `sync_icons.py`.

### Data tables

| Table | Written by | Used by |
|---|---|---|
| `airline_icons` | `sync_icons.py` (or the n8n UI) | **Lookup Icon** — logo per ICAO/IATA code for all three displays |
| `missing_tailfin` | **Log Missing Icon** (native Data Table upsert, table picked by name, keyed by airline: ICAO designator, else the callsign's ICAO prefix, else IATA; fills `icao`, `iataCode`, `flightNumber`, `tail`, and `name`/`country` from adsbdb), live workflow only, local debugging. Not logged: registration callsigns, aircraft with no airline code, or runs where Lookup Icon failed. `sync_icons.py` removes rows once their logo is added | You: airlines that showed the generic `00` tail and still need a logo. Fill `category`/`comments` by hand; the workflow never overwrites them |

### `.env` (gitignored)

| Key | Used for |
|---|---|
| `n8n` | n8n public-API key (`X-N8N-API-KEY`) — `sync_icons.py`, workflow sync checks |
| `n8nurl` | n8n `host:port` |
| `n8nworkflow` | Id of the live aircraft workflow |
| `n8nAllowHttp` | Optional. `1` lets `sync_icons.py` send the API key over plain HTTP to a non-local `n8nurl` (a trusted LAN). Without it, that's refused |

Keep it private: `chmod 600 .env` (and `chmod 600` the `.local.json`
workflow copy, which holds your coordinates and device IPs).
`sync_icons.py` refuses to send the API key over plain HTTP to a non-local
host unless `n8nAllowHttp=1` is set, and never follows redirects, which would
forward the key.

**Flow:**

1. **Every 30s** — Schedule Trigger. (OpenSky's free tier is ~4000 API
   credits/day; 30s polling stays comfortably inside that.)
2. **Position stage, run in parallel:**
   - **Fetch Nearby States** — OpenSky's bounding-box query for aircraft near
     home coordinates, authenticated by the `OpenSky API` OAuth2 credential.
   - **Fetch Nearby States (FR24)** — the same bounding box against
     FlightRadar24's live feed (the unofficial
     `data-cloud.flightradar24.com/zones/fcgi/feed.js` endpoint the
     [FlightRadarAPI](https://pypi.org/project/FlightRadarAPI/) Python/Node
     wrappers call), using its `bounds` parameter. Airborne only
     (`gnd=0`, `vehicles=0`, `maxage=90`): ground traffic at Changi is most
     of the box and was filtered out in code anyway.
   - **Merge Position Data** — waits for both, joins them into one item.
3. **Nearest Aircraft** (Code node) — unions both position lists, de-duplicated
   by `icao24` (FR24 reports it uppercase, OpenSky lowercase; OpenSky's entry
   wins on overlap since it's the documented, sanctioned source — FR24 only
   fills in coverage gaps, e.g. an aircraft one network's ground receivers
   missed but the other's caught), then haversine-distance-sorts the combined
   pool. It picks one aircraft per cycle: when several are within 8 km
   (`ROTATION_RADIUS_KM`, genuinely overhead), each cycle shows the one
   shown least recently (`shownAt` in workflow static data), so no aircraft
   stays hidden behind the others; when none is that close,
   it shows the single closest one in the search box. Two things override
   that: an aircraft squawking 7500/7600/7700 anywhere in the box is shown
   every cycle until the squawk clears (`emergency: true`; squawk from OpenSky
   index 14 or FR24 field 6), and the optional bearing window
   (`BEARING_MIN_DEG`/`BEARING_MAX_DEG`) drops everything outside it. Positions more than 90 seconds old
   (`MAX_POSITION_AGE_S`, by the feeds' own clock) are dropped. Altitude leaves this
   node already in feet (`altitudeFt`: OpenSky reports metres, FR24 feet) and
   callsigns trimmed and upper-cased. It also reports a `state`:
   - `AIRCRAFT`: one was picked.
   - `EMPTY`: at least one feed answered and nothing is in the box.
   - `UPSTREAM_ERROR`: both feeds failed. That's an outage, not an empty sky,
     so the displays and the dedupe/rotation state are left alone.
4. **Aircraft Found?** / **Sky Empty?** — `AIRCRAFT` carries on; `EMPTY`
   clears all three displays; `UPSTREAM_ERROR` changes nothing on
   screen and raises an alert after 10 polls (~5 min) in a row (step 11).
5. **Lookup Route (adsbdb)** — free lookup at
   [adsbdb.com](https://api.adsbdb.com) resolving callsign -> origin/destination
   airports + airline IATA code. The FR24 side needs no second call: the
   bounds feed from step 2 already carries each aircraft's route (fields
   11/12) and airline ICAO designator (field 18), matched on the aircraft's
   icao24 hex first and the normalized callsign second. The callsign is
   URL-encoded into the adsbdb request. It's a Code node that caches each
   callsign's route in workflow static data (`adsbdbRoute`) for 1h, 30 min
   when adsbdb has no record (its 404, passed on as `unknown callsign`);
   network errors aren't cached.
   (The matrix branch's **Lookup Aircraft (adsbdb)** caches each airframe's
   registration/type in workflow static data for 6h, 1h for unknown hexes.)
6. **Compare Routes** (Code node) — adsbdb and hexdb.io both resolve routes
   from a static flight-number table that can hold decade-old records (a real
   example hit during development: callsign `TGW543`/`TR543` still resolved to
   a 2012-era Tiger Airways Australia domestic route, `SYD-MEL`, on both
   services — even though `TR` is Scoot's IATA code today and Scoot has never
   flown that route). This node decides which route to trust:
   - A live FR24 match wins outright (it reflects what's actually airborne
     right now, not a static table).
   - Otherwise, adsbdb's route is used only if the aircraft's real position
     fits it: within 150 km of either airport, or within 100 km of the
     great-circle track between them (so en-route overflights count).
   - adsbdb's IATA flight number (`callsignIata`, e.g. `SQ12`) is only used
     with adsbdb's own route: when it's the trusted source, or FR24's route
     agrees with it. Otherwise the displays show the ATC callsign (kept as
     `adsbdbCallsignIata` for the log).
   - adsbdb's airline (used for the logo when FR24 names none) only counts when
     its route is trusted, or its ICAO code matches FR24's airline or, if FR24
     has none, the callsign's prefix. Otherwise the generic `00` tail is shown.
   - If only one source has data at all (e.g. adsbdb has no record for a
     private/GA or military/cargo callsign, but FR24 has a filed flight plan
     for it, or vice versa), that source alone is used — confirmed live: a
     callsign `ATN730` cycle had no adsbdb record at all, and FR24 alone
     supplied both the route and the airline (its ICAO designator, feed
     field 18).
   - The cycle is skipped entirely (previous display stays) only when the
     adsbdb request itself failed (network/HTTP error) *and* FR24 has no entry
     for the callsign. If adsbdb answered but simply has no route and FR24 has
     nothing either, the cycle is not skipped: the clock shows the bare
     callsign.
   The full comparison (`adsbdb`, `fr24`, `match`, `trustedRoute`,
   `trustedSource`) stays on the item, visible in the n8n execution log for
   every run, so a bad upstream record is obvious at a glance.
7. **Lookup Icon** — Data Table node: one query against `airline_icons` for
   the ICAO match, the IATA match and the `00` row (see *Icon pipeline*).
8. **Build Payload** — constructs the AWTRIX NG pushed-app JSON from the
   verified route, e.g.:
   ```json
   { "text": [{ "text": "SQ123", "color": "#FFFFFF" }, { "text": " SIN-KUL", "color": "#3EE08A" }], "icon": "data:image/gif;base64,R0lGODdhCAAIAIQAA...", "durationMs": 5000, "textCase": "asTyped" }
   ```
   Falls back to callsign-only text if neither source has a trustworthy
   route, and to the generic `00` tail if there's no logo for the airline
   (or the airline's row has no `icon8`). TC002 checks `icon16`, and without a
   logo it drops the generic tail and gives the text the full width.
   The node outputs `{ payload, changed }` (plus `iconCode` in the live
   workflow, for the local-debug **Missing Icon?** branch, which logs each
   airline that fell back to `00` at most once an hour). `changed` is false
   when the payload is identical to the last one pushed: a re-PUT restarts
   the clock's scroll, so **Clock Payload Changed?** skips it, but it is still
   re-sent every 5 minutes in case the clock rebooted. **Build Payload TC002**
   does the same by returning nothing, but re-sends every minute: on NG 1.3.0
   an identical re-PUT doesn't restart the scroll. The new signature is only *prepared*
   here (`pendingPush` in static data). Nearest Aircraft resets all of this
   whenever the clocks are cleared.
9. **Push to Clock** — `PUT http://<CLOCK_IP>/api/v1/apps/pushed/adsb` (with
   `Content-Type: application/json`). When no aircraft is overhead, **Clear
   Clock** instead sends `DELETE http://<CLOCK_IP>/api/v1/apps/adsb`.
10. **Record Push (TC001 / TC002 / Matrix)** — after each push. On success it
    commits the prepared dedupe signature, so a failed push is retried on the
    very next poll instead of waiting for the next re-send. It also keeps
    per-display health in workflow static data (`health.tc001` etc.):
    consecutive failures, the last error, the last successful push and which
    aircraft it showed. `shownAt` only says what was *selected*. The feeds'
    health is under `health.opensky`, `health.fr24` and `health.upstream`.
11. **Track Health** / **Health Alert** — Health Alert outputs one item per
    alert, and one more when that problem clears:
    - both feeds down for 10 polls (~5 min), or one of them for 60 (~30 min)
    - a display failing 10 pushes in a row
    - adsbdb, Lookup Icon or a Clear request failing 10 times in a row over at
      least 30 minutes (counted by **Track Health**)

    Each item has `host`, `severity` (`warning`, or `ok` for a recovery),
    `title`, `message`, `source` and `at`. In the templates nothing uses it:
    **connect a notification node** (ntfy, email, Telegram, ...) to its output
    to get told. (The author's live workflow posts it to an email Worker.) For
    crashes it can't see, also set an n8n *Error Workflow* (Workflow settings)
    built on an Error Trigger; throttle it, since a broken workflow fails every
    30s.

Remember to flip the workflow to **Active** in n8n once it's configured — it
imports inactive by default.

> **A note on `$('NodeName')` references after a `Merge` node:** every
> `$('NodeName').item.json` reference anywhere in this workflow uses
> `.first().json` instead. n8n's `.item` accessor resolves the *paired* input
> item by tracing lineage back through the graph, and that trace breaks with
> `Cannot read properties of undefined` once an item has passed through a
> branch-then-rejoin — even via a proper `Merge` node, confirmed by
> reproducing it on a disposable test workflow. `.first()` just grabs a
> node's first output item directly, with no lineage-tracing involved, so it
> works identically before or after any `Merge` in the graph. If you edit any
> Code node or expression here, keep using `.first()`, not `.item`.

## Repo layout

```
.
├── README.md
├── convert_tiles.py          # one tail logo -> 8x8 / 16x16 / 24x24 GIF
├── requirements.txt          # pinned Pillow + numpy
├── sync_icons.py             # ../TailFin/tailfin/*.webp -> n8n `airline_icons` data table
├── export_template.py        # .local.json -> per-clock templates (pruned, scrubbed, leak-checked)
├── tests/                    # unittest suite: venv/bin/python -m unittest discover -s tests
├── .github/workflows/ci.yml  # runs the tests on push / PR
├── n8n_tc001_aircraft_workflow.json  # importable TC001 template (placeholders, no logos)
├── n8n_tc002_aircraft_workflow.json  # importable TC002 (AWTRIX NG) template (placeholders, no logos)
├── n8n_tc002_ulanzi_firmware_aircraft_workflow.json  # TC002 on stock Ulanzi firmware (frozen)
├── n8n_aircraft_workflow.local.json  # live workflow copy, real config (gitignored)
├── airline_icons.backup.json # export of the airline_icons table (gitignored)
├── TC002-PUSH-NOTES.md       # TC002 stock-firmware HTTP push API notes
└── .env                      # n8n URL and API key (gitignored, chmod 600)

../TailFin/tailfin/           # source tail logos, <IATA>.webp / <ICAO>.webp (separate folder, not in git)
../Mini Flightwall/matrix64_aircraft_workflow.local.json   # must stay identical to the .local.json here
```

## Before you publish this repo

- **`.env`** holds your n8n API key — already gitignored, do not remove that entry.
- **`tailfin/`** contain airline tail logos and derivatives of them —
  these are third-party trademarked assets, not yours to redistribute, so
  they're gitignored by default. Publish the pipeline (the scripts), not the
  logo files themselves. If you fork this for your own use, regenerate them
  locally from your own source images.
- **`*.local.json`** and **`airline_icons.backup.json`** hold your real
  config and the logo images — gitignored, keep them that way.
- **`n8n_tc001_aircraft_workflow.json` / `n8n_tc002_aircraft_workflow.json`**
  — only ever regenerate them with `export_template.py`, which placeholders
  the Config values and data-table ids and refuses to write if a real value
  leaks through. Don't hand-edit real values into them. The frozen
  `n8n_tc002_ulanzi_firmware_aircraft_workflow.json` already has placeholders.
