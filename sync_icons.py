"""
Syncs airline logos from the TailFin folder into the n8n `airline_icons` data table.

No display stores icons -- every push carries the logo inline as base64. The
workflow's Lookup Icon node fetches the logo row from this table each run:

  code    logo code = TailFin filename, lowercased (sq, tr, asy, 00)
  icao    ICAO airline designator of the airline the logo shows -- the primary
          lookup key (FR24 feed field 18 / adsbdb airline.icao). Blank when not
          confidently known; must be unique across rows.
  iata    IATA code -- secondary key (adsbdb airline.iata). Blank for 00 and
          for ICAO-named logos.
  name    airline name (informational)
  icon8   8x8 GIF, base64  (TC001 / AWTRIX NG `icon`)
  icon16  16x16 GIF, base64 (TC002 `image[].data`)
  icon24  24x24 raw little-endian RGB565, base64 -- 1152 bytes / 1536 chars
          (64x64 matrix `iconData`, drawn straight into a uint16_t buffer)

By default only logos not yet in the table are converted (the ~3000px sources
take ~2s each), plus any icon column that's empty on an existing row -- so a
newly added size column backfills without --all. The workflow itself is never touched -- adding a logo is just
new rows.

Usage:
  venv/bin/python sync_icons.py --dry-run                   # which logos are new
  venv/bin/python sync_icons.py --icao zz=ZZA --name "zz=Zed Air"
  venv/bin/python sync_icons.py --codes sq,tr               # re-convert updated logos
  venv/bin/python sync_icons.py --icao 3y=MYU               # fix a mapping, no conversion
  venv/bin/python sync_icons.py --all                       # re-convert everything

Any row in the workflow's `missing_tailfin` to-do table whose airline now has
a logo here (same ICAO-then-IATA rule as Lookup Icon) is removed afterwards.

Reads `n8n` (API key) and `n8nurl` from .env. Plain http:// to anything but
localhost is refused unless .env also has n8nAllowHttp=1; redirects are never
followed, so the key can't be forwarded elsewhere. Every write also exports the
whole table to airline_icons.backup.json (gitignored -- the logos are
third-party trademarks).
"""
import argparse
import base64
import functools
import glob
import http.client
import io
import ipaddress
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np
from PIL import Image

from convert_tiles import prepare, render

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_INPUT = os.path.join(HERE, "..", "TailFin", "tailfin")
BACKUP = os.path.join(HERE, "airline_icons.backup.json")
TABLE_NAME = "airline_icons"
# The live workflow's to-do list of airlines that fell back to the 00 tail.
MISSING_TABLE = "missing_tailfin"
COLUMNS = ("code", "icao", "iata", "name", "icon8", "icon16", "icon24")
SIZES = {"icon8": 8, "icon16": 16, "icon24": 24}
# Columns stored as raw RGB565 instead of GIF (the matrix firmware has no
# image decoder); same crop/quantize as the GIFs, only the packing differs.
RAW565 = {"icon24"}

# AWTRIX NG rejects request bodies over 8192 bytes; leave room for the text.
MAX_ICON_B64 = 6000
# Concurrent n8n API writes (row upserts / deletes).
API_WORKERS = 6
# Retries for transient failures (connection errors, 429, 5xx) on requests
# that are safe to repeat.
API_RETRIES = 3
RETRY_STATUS = {429, 500, 502, 503, 504}
PAGE_LIMIT = 250


# --- n8n ---------------------------------------------------------------------

def _is_local(host):
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@functools.cache
def load_env():
    path = os.path.join(HERE, ".env")
    if not os.path.exists(path):
        raise SystemExit(f"No .env next to {os.path.basename(__file__)} -- see README (.env section)")
    env = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip("'\"")
    missing = [k for k in ("n8n", "n8nurl") if not env.get(k)]
    if missing:
        raise SystemExit(f".env is missing {', '.join(missing)} -- see README (.env section)")
    base = env["n8nurl"] if env["n8nurl"].startswith(("http://", "https://")) else f"http://{env['n8nurl']}"
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme == "http" and not _is_local(parsed.hostname or ""):
        # The API key travels in a header, readable by anything on the path.
        if env.get("n8nAllowHttp", "").lower() not in ("1", "true", "yes"):
            raise SystemExit(f"Refusing to send the n8n API key over plain HTTP to {parsed.hostname}. "
                             "Use an https:// n8nurl (or localhost), or accept the risk on a trusted "
                             "LAN by adding n8nAllowHttp=1 to .env.")
        print(f"WARNING: n8n API key is sent over plain HTTP to {parsed.hostname} (n8nAllowHttp=1).",
              file=sys.stderr)
    return base.rstrip("/"), env["n8n"]


_local = threading.local()  # one keep-alive connection per worker thread
_RECONNECT = (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError)


def _connection(base):
    conn = getattr(_local, "conn", None)
    if conn is None or getattr(_local, "base", None) != base:
        if conn is not None:
            conn.close()
        u = urllib.parse.urlparse(base)
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = _local.conn = cls(u.hostname, u.port, timeout=60)
        _local.base = base
    return conn


def _drop_connection():
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
    _local.conn = None


def api(method, path, body=None, query=None, retry=None):
    """One n8n public-API call over this thread's keep-alive connection.
    GETs, upserts and deletes by id are retried on transient failures;
    anything else only when retry=True. Redirects are never followed: the
    API key would go wherever Location points, including another host."""
    base, key = load_env()
    prefix = urllib.parse.urlparse(base).path.rstrip("/")
    target = f"{prefix}/api/v1{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
    data = json.dumps(body).encode() if body is not None else None
    headers = {"X-N8N-API-KEY": key, "Content-Type": "application/json"}
    retry = method in ("GET", "DELETE") if retry is None else retry
    attempts = API_RETRIES + 1 if retry else 1
    attempt = 0
    stale_retry_used = False
    while True:
        conn = _connection(base)
        reused = conn.sock is not None
        try:
            conn.request(method, target, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except (OSError, http.client.HTTPException) as e:
            _drop_connection()
            # The server closing an idle keep-alive connection is not a
            # failed request: reconnect once, whatever the method.
            if reused and isinstance(e, _RECONNECT) and not stale_retry_used:
                stale_retry_used = True
                continue
            attempt += 1
            if attempt < attempts:
                time.sleep(2 ** (attempt - 1))
                continue
            raise SystemExit(f"n8n {method} {path} failed: {e or type(e).__name__} (is n8n reachable at {base}?)")
        if 300 <= resp.status < 400:
            raise SystemExit(f"n8n redirected {method} {base}{target} to {resp.getheader('Location')} "
                             f"(HTTP {resp.status}); refusing to follow with the API key -- fix n8nurl in .env")
        if resp.status >= 400:
            attempt += 1
            if resp.status in RETRY_STATUS and attempt < attempts:
                time.sleep(2 ** (attempt - 1))
                continue
            raise SystemExit(f"n8n {method} {path} failed: HTTP {resp.status} {raw.decode(errors='replace')[:500]}")
        return json.loads(raw) if raw.strip() else None


def paginate(path):
    """All items of a cursor-paginated n8n list endpoint."""
    items, cursor = [], None
    while True:
        page = api("GET", path, query={"limit": PAGE_LIMIT, **({"cursor": cursor} if cursor else {})})
        items += page["data"]
        cursor = page.get("nextCursor")
        if not cursor:
            return items


@functools.cache
def list_tables():
    return paginate("/data-tables")


def find_table(create):
    tables = list_tables()
    match = [t for t in tables if t["name"] == TABLE_NAME]
    if match:
        table_id = match[0]["id"]
        have = {c["name"] for c in match[0].get("columns", [])}
        for col in COLUMNS:
            if col in have:
                continue
            if not create:
                print(f"Column '{col}' missing -- it will be added")
                continue
            api("POST", f"/data-tables/{table_id}/columns", {"name": col, "type": "string"})
            print(f"Added column '{col}' to '{TABLE_NAME}'")
        return table_id
    if not create:
        print(f"No '{TABLE_NAME}' data table yet -- it will be created")
        return None
    # First run on a fresh n8n: the Lookup Icon node then needs this table selected.
    table = api("POST", "/data-tables", {"name": TABLE_NAME,
                                         "columns": [{"name": c, "type": "string"} for c in COLUMNS]})
    print(f"Created '{TABLE_NAME}' data table (id {table['id']}) -- select it in the Lookup Icon node")
    return table["id"]


def read_rows(table_id):
    rows = paginate(f"/data-tables/{table_id}/rows")
    return {r["code"]: {c: r.get(c) or "" for c in COLUMNS} for r in rows}


def upsert(table_id, row):
    api("POST", f"/data-tables/{table_id}/rows/upsert", {
        "filter": {"type": "and", "filters": [{"columnName": "code", "condition": "eq", "value": row["code"]}]},
        "data": row,
        "returnData": False,
    }, retry=True)  # keyed on code, so repeating it is harmless


def callsign_prefix(row):
    """The ICAO prefix of an airline-style callsign (GCR7964 -> gcr), as the
    live workflow's Missing Icon Row derives it."""
    callsign = (row.get("flightNumber") or "").strip().upper()
    return callsign[:3].lower() if len(callsign) > 3 and callsign[:3].isalpha() and callsign[3].isdigit() else None


def missing_coverage(row, icaos, iatas):
    """'covered', 'guess' or None for one missing_tailfin row.

    Lookup Icon only queries the ICAO designator the feeds reported and
    adsbdb's IATA code. Missing Icon Row falls back to the callsign prefix
    when the feeds had no ICAO, and stores that guess in `icao` too, so an
    `icao` equal to the callsign prefix may be a guess Lookup Icon never asks
    for. Such a row only counts as covered through its IATA code; a match on
    the guessed ICAO alone is reported as 'guess' and left in place."""
    icao = (row.get("icao") or "").lower()
    iata = (row.get("iataCode") or "").lower()
    if iata and iata in iatas:
        return "covered"
    if not icao or icao not in icaos:
        return None
    guess = row.get("icaoGuess")
    is_guess = (guess or "").lower() == icao if guess is not None else icao == callsign_prefix(row)
    return "guess" if is_guess else "covered"


def prune_missing(icon_rows, dry_run):
    """Drop missing_tailfin rows the workflow would now match to a logo, by the
    same rule as Lookup Icon: the row's ICAO designator, else its IATA code."""
    tables = list_tables()
    match = [t for t in tables if t["name"] == MISSING_TABLE]
    if not match:
        return
    table_id = match[0]["id"]
    icaos = {r["icao"].lower() for r in icon_rows.values() if r["icao"]}
    iatas = {r["iata"].lower() for r in icon_rows.values() if r["iata"]}
    rows = paginate(f"/data-tables/{table_id}/rows")
    status = {r["id"]: missing_coverage(r, icaos, iatas) for r in rows}
    covered = [r for r in rows if status[r["id"]] == "covered"]
    guessed = [r for r in rows if status[r["id"]] == "guess"]
    if guessed:
        print(f"Kept in '{MISSING_TABLE}' (logo matches only a callsign-prefix guess the workflow "
              f"doesn't look up; check by hand): "
              + ", ".join(sorted(f"{r.get('airline') or '?'} ({r.get('flightNumber') or '-'})" for r in guessed)))
    if not covered:
        return
    names = ", ".join(sorted(r["airline"] or "?" for r in covered))
    if dry_run:
        print(f"Would remove from '{MISSING_TABLE}' (logo now in table): {names}")
        return
    def delete(r):
        # The filter must be compact JSON -- n8n rejects the '+' a space encodes to.
        f = json.dumps({"type": "and", "filters": [{"columnName": "id", "condition": "eq", "value": r["id"]}]},
                       separators=(",", ":"))
        api("DELETE", f"/data-tables/{table_id}/rows/delete", query={"filter": f})

    with ThreadPoolExecutor(API_WORKERS) as pool:
        list(pool.map(delete, covered))
    print(f"Removed from '{MISSING_TABLE}' (logo now in table): {names}")


def write_backup(rows, path=None):
    """Atomically write the table export, readable only by the owner."""
    path = path or BACKUP
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".backup-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=1)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# --- icons -------------------------------------------------------------------

def rgb565(gif_bytes):
    """Little-endian RGB565, row-major -- what the matrix firmware reads."""
    px = np.asarray(Image.open(io.BytesIO(gif_bytes)).convert("RGB"), dtype=np.uint16)
    r, g, b = px[..., 0], px[..., 1], px[..., 2]
    return (((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)).astype("<u2").tobytes()


def encode(job):
    """All requested icon columns for one logo; the expensive crop runs once."""
    path, cols, mode = job
    flat = prepare(path, mode)
    out = {}
    for col in cols:
        buf = io.BytesIO()
        render(flat, buf, size=SIZES[col])
        data = buf.getvalue()
        if col in RAW565:
            data = rgb565(data)
            if len(data) != SIZES[col] ** 2 * 2:
                raise ValueError(f"{path}: {col} packed to {len(data)} bytes")
        out[col] = base64.b64encode(data).decode("ascii")
    return out


def source_paths(input_dir):
    paths = sorted(glob.glob(os.path.join(input_dir, "*.webp")))
    return {os.path.splitext(os.path.basename(p))[0].lower(): p for p in paths}


def convert_codes(cols_by_code, paths_by_code, mode):
    # One job per logo (each source is a ~3000px webp), fanned out across cores.
    codes = list(cols_by_code)
    with ProcessPoolExecutor() as pool:
        results = pool.map(encode, [(paths_by_code[c], cols_by_code[c], mode) for c in codes])
        out = dict(zip(codes, results))
    for code, icons in out.items():
        for col, b64 in icons.items():
            if len(b64) > MAX_ICON_B64:
                raise SystemExit(f"{code}: {col} is {len(b64)} base64 chars, too big to push")
    return out


def parse_pairs(values, what):
    pairs = {}
    for v in values:
        if "=" not in v:
            raise SystemExit(f"--{what} expects CODE=VALUE, got {v!r}")
        code, value = v.split("=", 1)
        pairs[code.strip().lower()] = value.strip()
    return pairs


def parse_icao(values):
    """--icao CODE=ICAO pairs, lowercased: three letters, or empty to clear."""
    pairs = {code: icao.lower() for code, icao in parse_pairs(values, "icao").items()}
    bad = [f"{code}={icao}" for code, icao in pairs.items() if icao and not re.fullmatch(r"[a-z]{3}", icao)]
    if bad:
        raise SystemExit(f"--icao needs a three-letter ICAO designator (or empty to clear), got: {', '.join(bad)}")
    return pairs


def lowercase_codes(rows):
    """Rows whose icao/iata was typed in the n8n UI with capitals or spaces,
    fixed. Lookup Icon compares lowercase, so `SIA` would never match."""
    fixed = {}
    for code, row in rows.items():
        clean = {c: row[c].strip().lower() for c in ("icao", "iata")}
        if any(row[c] != v for c, v in clean.items()):
            fixed[code] = {**row, **clean}
    return fixed


def main():
    parser = argparse.ArgumentParser(description="Sync TailFin logos into the n8n airline_icons data table.")
    parser.add_argument("--input", default=DEFAULT_INPUT, help="TailFin folder of <CODE>.webp tail logos")
    parser.add_argument("--mode", choices=["emblem", "fin", "tight"], default="emblem",
                        help="Cropping mode passed to convert_tiles.convert()")
    parser.add_argument("--codes", default="", help="Comma-separated codes to re-convert (updated logos)")
    parser.add_argument("--all", action="store_true", help="Re-convert every logo")
    parser.add_argument("--icao", action="append", default=[], metavar="CODE=ICAO",
                        help="Set a row's ICAO designator (empty value clears it); repeatable")
    parser.add_argument("--name", action="append", default=[], metavar="CODE=NAME",
                        help="Set a row's airline name; repeatable")
    parser.add_argument("--dry-run", action="store_true", help="Report what would change; write nothing")
    args = parser.parse_args()

    sources = source_paths(args.input)
    if "00" not in sources:
        raise SystemExit(f"No 00.webp (generic fallback tail) in {args.input}")
    table_id = find_table(create=not args.dry_run)
    rows = read_rows(table_id) if table_id else {}

    icao_set = parse_icao(args.icao)
    name_set = parse_pairs(args.name, "name")
    forced = {c.strip().lower() for c in args.codes.split(",") if c.strip()}
    # --codes re-converts, so it needs a source image; --icao/--name can also
    # fix a table-only row.
    no_source = forced - set(sources)
    if no_source:
        raise SystemExit(f"--codes needs a source logo in {args.input}; none for: {', '.join(sorted(no_source))}")
    unknown = (set(icao_set) | set(name_set)) - set(sources) - set(rows)
    if unknown:
        raise SystemExit(f"No source logo or table row for: {', '.join(sorted(unknown))}")

    new = sorted(set(sources) - set(rows))
    convert_set = set(sources) if args.all else set(new) | forced
    # Which icon columns to (re)convert per code: every one for new/forced
    # logos, otherwise just the ones still empty (e.g. a newly added size).
    convert_cols = {c: list(SIZES) for c in convert_set}
    for code, row in rows.items():
        if code in sources and code not in convert_set:
            empty = [col for col in SIZES if not row[col]]
            if empty:
                convert_cols[code] = empty
    backfill = sorted(set(convert_cols) - convert_set)
    orphans = sorted(set(rows) - set(sources))

    # Build the rows that will be written.
    recased = lowercase_codes(rows)
    changed = {}
    for code in sorted(set(convert_cols) | set(icao_set) | set(name_set) | set(recased)):
        row = dict(recased.get(code) or rows.get(code) or {
            "code": code,
            # 2-char logo names are IATA codes; 3-letter ones are ICAO designators.
            "icao": code if len(code) == 3 and code.isalpha() else "",
            "iata": code if len(code) == 2 and code != "00" else "",
            "name": "", "icon8": "", "icon16": "", "icon24": "",
        })
        if code in icao_set:
            row["icao"] = icao_set[code]
        if code in name_set:
            row["name"] = name_set[code]
        changed[code] = row

    # ICAO designators must be unique, or the lookup could pick either logo.
    merged = {**rows, **changed}
    owners = {}
    for code, row in merged.items():
        if row["icao"]:
            owners.setdefault(row["icao"], []).append(code)
    dupes = {k: v for k, v in owners.items() if len(v) > 1}
    if dupes:
        raise SystemExit("ICAO designator on more than one row: "
                         + "; ".join(f"{k.upper()} -> {', '.join(v)}" for k, v in dupes.items()))

    print(f"Source logos: {len(sources)}, table rows: {len(rows)}")
    print(f"New: {', '.join(new) or '-'}")
    if forced or args.all:
        print(f"Re-convert: {'all' if args.all else ', '.join(sorted(forced))}")
    if backfill:
        cols = sorted({col for c in backfill for col in convert_cols[c]})
        print(f"Backfill {', '.join(cols)}: {len(backfill)} row(s)")
    for code in sorted(changed):
        before, after = rows.get(code, {}), changed[code]
        meta = [f"{c}={after[c] or '-'}" for c in ("icao", "iata", "name")
                if before.get(c, None) != after[c]]
        if meta:
            print(f"  {code}: {', '.join(meta)}")
    no_icao = sorted(c for c in new if not changed[c]["icao"])
    if no_icao:
        print(f"New with no ICAO (only matched by IATA): {', '.join(no_icao)} -- set with --icao CODE=ICAO")
    if orphans:
        print(f"Rows with no source logo (kept): {', '.join(orphans)}")
    if args.dry_run or not changed:
        print("Nothing written." if changed else "Already up to date. Nothing written.")
        prune_missing(merged, args.dry_run)
        return

    if table_id is None:
        table_id = find_table(create=True)
    if convert_cols:
        for code, icons in convert_codes(convert_cols, sources, args.mode).items():
            changed[code].update(icons)
    with ThreadPoolExecutor(API_WORKERS) as pool:
        list(pool.map(lambda row: upsert(table_id, row), changed.values()))
    print(f"Upserted {len(changed)} row(s) into '{TABLE_NAME}'")

    final = read_rows(table_id)
    missing = [c for c in changed if final.get(c) != changed[c]]
    if missing:
        raise SystemExit(f"Table doesn't match what was written for: {', '.join(missing)}")
    write_backup([final[c] for c in sorted(final)])
    print(f"{len(final)} rows verified; backup written to {os.path.relpath(BACKUP, HERE)}")
    prune_missing(final, dry_run=False)


if __name__ == "__main__":
    main()
