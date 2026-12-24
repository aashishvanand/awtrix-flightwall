"""
Generates the committed per-clock n8n templates from the live workflow copy
(n8n_aircraft_workflow.local.json):

  n8n_tc001_aircraft_workflow.json   TC001 (AWTRIX NG) only
  n8n_tc002_aircraft_workflow.json   TC002 only
  ../Mini Flightwall/n8n/matrix64_aircraft_workflow.json
                                     64x64 matrix only (when that repo is checked out alongside)

The live workflow drives every display from one poll (splitting it would
multiply OpenSky/FR24 calls), so each template is that workflow pruned to one
clock: the other displays' nodes, the live-only missing-icon debug log, the alert email and
every Config field nothing reads any more are removed. Every location- and
instance-specific value is replaced by a placeholder.

It refuses to write anything if either template has dead or broken wiring (a
reference to a removed node, a connection to or from a missing node, a node
unreachable from the trigger, an unused or missing Config field, a Config
reference it can't parse) or if any real value from the local Config or .env
leaks through. Both templates are built and checked before either is written.

Usage:
  venv/bin/python export_template.py
  venv/bin/python export_template.py --check   # only check the committed templates' wiring (CI)
"""
import argparse
import copy
import json
import os
import re
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(HERE, "n8n_aircraft_workflow.local.json")

TRIGGER = "Every 30s"
CONFIG = "Config (edit per location)"

# Never shipped in a template: the missing-icon debug log (airlines that fell
# back to the generic tail, logged to the missing_tailfin data table) and the
# author's alert email (a private Worker URL and credential). Templates leave
# Health Alert unconnected for the user's own notifier.
LIVE_ONLY_NODES = ["Missing Icon?", "Missing Icon Row", "Log Missing Icon (Data Table)", "Send Alert Email"]

# Exact code edits for the templates, (node, parameter, old, new). In the live
# workflow Build Payload also outputs iconCode for the missing-icon log; the
# template has no log, so it drops it. Each `old` must match exactly once, so
# a change to the live code stops the export instead of producing a
# half-edited template.
TEMPLATE_EDITS = {
    "tc001": [
        ("Build Payload", "jsCode", "const iconCode = iconRow ? iconRow.code : '00';\n", ""),
        ("Build Payload", "jsCode",
         "// iconCode rides alongside (not inside) the clock payload so Missing Icon?\n"
         "// can log fallbacks; Push to Clock sends only `payload`, and only when `changed`.\n"
         "return [{ json: { payload, iconCode, changed } }];",
         "// Push to Clock sends only `payload`, and only when `changed`.\n"
         "return [{ json: { payload, changed } }];"),
    ],
    "tc002": [],
    "matrix": [],
}

# Nodes that belong to exactly one display; everything else is shared.
DISPLAY_NODES = {
    "tc001": ["Build Payload", "Clock Payload Changed?", "Push to Clock", "Record Push (TC001)", "Clear Clock"],
    "tc002": ["Build Payload TC002", "Push to Clock 2 (TC002)", "Record Push (TC002)", "Clear Clock 2 (TC002)"],
    # The 64x64 matrix has its own template in the Mini Flightwall repo.
    "matrix": ["Lookup Aircraft (adsbdb)", "Merge Matrix Data", "Build Payload (Matrix64)",
               "Build Playlist (Matrix64)", "Push to Matrix", "Record Push (Matrix)", "Clear Matrix"],
}
TEMPLATES = {
    "tc001": ("n8n_tc001_aircraft_workflow.json", "Ulanzi TC001 - Aircraft Overhead"),
    "tc002": ("n8n_tc002_aircraft_workflow.json", "Ulanzi TC002 - Aircraft Overhead"),
}
# The matrix template lives in the Mini Flightwall repo; generated when that
# checkout sits next to this one.
MATRIX_TEMPLATE = os.path.join("..", "Mini Flightwall", "n8n", "matrix64_aircraft_workflow.json")
if os.path.isdir(os.path.join(HERE, os.path.dirname(MATRIX_TEMPLATE))):
    TEMPLATES["matrix"] = (MATRIX_TEMPLATE, "Matrix64 - Aircraft Overhead")

CONFIG_PLACEHOLDERS = {
    "HOME_LAT": 0,
    "HOME_LON": 0,
    "RADIUS_DEG": None,  # not location-identifying; kept as-is
    "BEARING_MIN_DEG": None,  # not secret, but reset by CONFIG_DEFAULTS
    "BEARING_MAX_DEG": None,
    "ROTATION_RADIUS_KM": None,
    "FLIGHT_COLOR": None,
    "ROUTE_COLOR": None,
    "CLOCK_DURATION_S": None,
    "CLOCK2_DURATION_S": None,
    "CLOCK_IP": "YOUR_CLOCK_IP",
    "CLOCK2_IP": "YOUR_CLOCK2_IP",
    "MATRIX_IP": "YOUR_MATRIX_IP",
}
# Personal choices that aren't secret: templates ship the default, not the live
# value. (Not placeholders: 0 and 360 would be hopeless as leak-check strings.)
CONFIG_DEFAULTS = {"BEARING_MIN_DEG": 0, "BEARING_MAX_DEG": 360, "ROTATION_RADIUS_KM": 8,
                   "FLIGHT_COLOR": "#FFFFFF", "ROUTE_COLOR": "#3EE08A",
                   "CLOCK_DURATION_S": 5, "CLOCK2_DURATION_S": 10}
# Data Table nodes that pick their table by id get a placeholder named after
# the node; credentials keep their name but lose this instance's id.
TABLE_PLACEHOLDER = "YOUR_{}_TABLE_ID"
TABLE_PLACEHOLDERS = {"Lookup Icon": "YOUR_AIRLINE_ICONS_TABLE_ID"}
CREDENTIAL_PLACEHOLDER = "YOUR_CREDENTIAL_ID"
# Workflow settings copied into the templates. Anything else (errorWorkflow,
# callerIds, ...) names objects in this n8n instance and is dropped.
SETTINGS_KEEP = {"executionOrder", "binaryMode", "availableInMCP", "saveExecutionProgress",
                 "saveManualExecutions", "saveDataErrorExecution", "saveDataSuccessExecution",
                 "executionTimeout", "timezone"}
POLL_SECONDS = 30
# A number within this many degrees of the real home coordinates (~1 km)
# counts as a leak, whatever its formatting.
COORD_TOLERANCE = 0.01
# Node ids are random per instance; templates get stable ones derived from the
# template and node name, so the output is deterministic and carries no ids
# from this instance.
NODE_ID_NAMESPACE = uuid.UUID("6f1c1d2e-8a51-4c4e-9f0b-2b1f5a7d3c90")


def load_env():
    env = {}
    path = os.path.join(HERE, ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.strip().split("=", 1)
                    env[k.strip()] = v.strip().strip("'\"")
    return env


def config_assignments(wf):
    node = next(n for n in wf["nodes"] if n["name"] == CONFIG)
    return node["parameters"]["assignments"]["assignments"]


def param_strings(value):
    """Every string inside a node's parameters (expressions and Code-node source)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from param_strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from param_strings(v)


_CONFIG_CALL = r"""\$\(\s*(?P<q>['"`])""" + re.escape(CONFIG) + r"(?P=q)\s*\)"
# .first().json, .last().json, .item.json, .all()[0].json
_ITEM = r"\s*\.\s*(?:first\s*\(\s*\)|last\s*\(\s*\)|item|all\s*\(\s*\)\s*\[\s*0\s*\])\s*\.\s*json"
_ACCESS = _CONFIG_CALL + _ITEM
# .FIELD or ['FIELD'] / ["FIELD"]
_FIELD = r"""\s*(?:\.\s*(?P<dot>[A-Za-z_$][\w$]*)|\[\s*(?P<fq>['"])(?P<br>[A-Za-z_$][\w$]*)(?P=fq)\s*\])"""
_DIRECT = re.compile(_ACCESS + _FIELD)
_ALIAS = re.compile(r"\b(?:const|let|var)\s+(?P<alias>[A-Za-z_$][\w$]*)\s*=\s*" + _ACCESS + r"\s*(?=[;\n])")
_DESTRUCTURE = re.compile(r"\b(?:const|let|var)\s*\{(?P<keys>[^{}]*)\}\s*=\s*" + _ACCESS + r"\s*(?=[;\n])")
_ALIAS_FIELD = re.compile(_FIELD)


def _field(m):
    return m.group("dot") or m.group("br")


class ConfigRefError(SystemExit):
    pass


def config_refs(node):
    """Config fields a node reads. Raises unless every mention of the Config
    node is in a form parsed here, so prune() can never drop a field that is
    really used:

      $('Config ...').first().json.FIELD        (also ['FIELD'], .item/.last()/.all()[0])
      const cfg = $('Config ...').first().json;  then only cfg.FIELD / cfg['FIELD']
      const { A, B: b, C = 1 } = $('Config ...').first().json;
    """
    refs = set()
    for text in param_strings(node["parameters"]):
        if CONFIG not in text:
            continue
        spans = []
        for m in _DIRECT.finditer(text):
            refs.add(_field(m))
            spans.append(m.span())
        for m in _DESTRUCTURE.finditer(text):
            for part in m.group("keys").split(","):
                part = part.strip()
                if not part:
                    continue
                key = re.match(r"([A-Za-z_$][\w$]*)\s*(?::\s*[A-Za-z_$][\w$]*)?\s*(?:=[^,]*)?$", part)
                if not key:
                    raise ConfigRefError(f"{node['name']}: can't parse Config destructuring {part!r}")
                refs.add(key.group(1))
            spans.append(m.span())
        for m in _ALIAS.finditer(text):
            alias = m.group("alias")
            spans.append(m.span())
            for use in re.finditer(r"(?<![\w$.])" + re.escape(alias) + r"(?![\w$])", text):
                if m.start() <= use.start() < m.end():
                    continue
                field = _ALIAS_FIELD.match(text, use.end())
                if not field:
                    snippet = text[use.start():use.start() + 40].split("\n")[0]
                    raise ConfigRefError(f"{node['name']}: Config alias used in a form export can't "
                                         f"follow: {snippet!r} -- use {alias}.FIELD")
                refs.add(_field(field))
        # Any other mention ($node["Config"], $items(...), a bare $('Config')
        # passed around) can hide which fields are read.
        for hit in re.finditer(re.escape(CONFIG), text):
            if not any(a <= hit.start() < b for a, b in spans):
                snippet = text[max(0, hit.start() - 20):hit.end() + 30].split("\n")[0]
                raise ConfigRefError(f"{node['name']}: unparseable Config reference near {snippet!r}")
    return refs


def implicit_config_readers(wf):
    """Nodes fed straight from Config that read it as $json/$input, which
    config_refs() can't attribute to a field."""
    direct = {c["node"] for kind in wf["connections"].get(CONFIG, {}).values()
              for branch in kind for c in branch}
    bad = []
    for n in wf["nodes"]:
        if n["name"] in direct and any(re.search(r"\$json\b|\$input\b", t) for t in param_strings(n["parameters"])):
            bad.append(n["name"])
    return bad


def prune(wf, keep_display):
    drop = {n for d, nodes in DISPLAY_NODES.items() if d != keep_display for n in nodes} | set(LIVE_ONLY_NODES)
    wf["nodes"] = [n for n in wf["nodes"] if n["name"] not in drop]
    conns = {}
    for src, outputs in wf["connections"].items():
        if src in drop:
            continue
        # Every connection type (main, ai_*, ...), not just main.
        conns[src] = {kind: [[c for c in (branch or []) if c["node"] not in drop] for branch in branches]
                      for kind, branches in outputs.items()}
    wf["connections"] = conns

    nodes = {n["name"]: n for n in wf["nodes"]}
    for node, param, old, new in TEMPLATE_EDITS[keep_display]:
        value = nodes[node]["parameters"][param]
        if value.count(old) != 1:
            raise SystemExit(f"{node}.{param} no longer matches the template edit -- update TEMPLATE_EDITS:\n  {old!r}")
        nodes[node]["parameters"][param] = value.replace(old, new)

    # Config fields nothing reads any more (other clocks' IPs, the log's n8n settings).
    used = set().union(*(config_refs(n) for n in wf["nodes"]))
    assignments = config_assignments(wf)
    assignments[:] = [a for a in assignments if a["name"] in used]
    return wf


def check(wf, label):
    names = {n["name"] for n in wf["nodes"]}
    problems = []
    for n in wf["nodes"]:
        for ref in set(re.findall(r"\$\('([^']+)'\)", json.dumps(n["parameters"]))):
            if ref not in names:
                problems.append(f"{n['name']} references removed node '{ref}'")
    for src, outputs in wf["connections"].items():
        if src not in names:
            problems.append(f"connections list missing source node '{src}'")
        if not isinstance(outputs, dict):
            problems.append(f"{src} has malformed connections")
            continue
        for kind, branches in outputs.items():
            for branch in branches or []:
                for c in branch or []:
                    if c.get("node") not in names:
                        problems.append(f"{src} ({kind}) connects to missing node '{c.get('node')}'")
    seen, todo = set(), [TRIGGER]
    while todo:
        cur = todo.pop()
        if cur in seen:
            continue
        seen.add(cur)
        todo += [c["node"] for branches in wf["connections"].get(cur, {}).values()
                 for b in branches or [] for c in b or []]
    problems += [f"{n} is unreachable from '{TRIGGER}'" for n in sorted(names - seen)]
    fields = {a["name"] for a in config_assignments(wf)}
    used = set().union(*(config_refs(n) for n in wf["nodes"]))
    problems += [f"Config field {f} is never used" for f in sorted(fields - used)]
    problems += [f"Config field {f} is used but not defined" for f in sorted(used - fields)]
    problems += [f"{n} reads Config implicitly via $json/$input -- use $('{CONFIG}').first().json.FIELD"
                 for n in implicit_config_readers(wf)]
    if problems:
        raise SystemExit(f"{label}: refusing to write\n  " + "\n  ".join(problems))


def scrub(wf, coords):
    """Replace real values with placeholders; return the set of real values
    removed. Real home coordinates are added to `coords` for the numeric leak
    check (a short string prefix both misses reformatted values and matches
    unrelated numbers)."""
    secrets = set()
    for a in config_assignments(wf):
        if a["name"] not in CONFIG_PLACEHOLDERS:
            raise SystemExit(f"Config field {a['name']} has no placeholder rule -- add one first")
        placeholder = CONFIG_PLACEHOLDERS[a["name"]]
        if placeholder is None:
            a["value"] = CONFIG_DEFAULTS.get(a["name"], a["value"])
            continue
        if a["name"] in ("HOME_LAT", "HOME_LON"):
            coords.add(float(a["value"]))
        else:
            secrets.add(str(a["value"]))
        a["value"] = placeholder
    for node in wf["nodes"]:
        table = node["parameters"].get("dataTableId")
        # "By Name" tables carry no instance id; anything else (id/list mode) does.
        if isinstance(table, dict) and table.get("mode") != "name":
            secrets.add(table["value"])
            slug = re.sub(r"[^A-Z0-9]+", "_", node["name"].upper()).strip("_")
            node["parameters"]["dataTableId"] = {"__rl": True, "mode": "id",
                                                 "value": TABLE_PLACEHOLDERS.get(node["name"], TABLE_PLACEHOLDER.format(slug))}
        for cred in (node.get("credentials") or {}).values():
            if cred.get("id"):
                secrets.add(cred["id"])
                cred["id"] = CREDENTIAL_PLACEHOLDER
    return secrets


def real_config_values(live, coords):
    """Every real value in the live Config, including fields a template drops:
    another display's IP can still sit in a comment of a node that is kept.
    Home coordinates go into `coords`, as in scrub()."""
    values = set()
    for a in config_assignments(live):
        if CONFIG_PLACEHOLDERS.get(a["name"], "") is None:
            continue  # shipped as-is
        if a["name"] in ("HOME_LAT", "HOME_LON"):
            coords.add(float(a["value"]))
        else:
            values.add(str(a["value"]))
    return values


def normalize(wf, template_name):
    """Instance-independent, deterministic node ids; no webhook ids; an
    explicit poll interval rather than n8n's default."""
    for node in wf["nodes"]:
        node["id"] = str(uuid.uuid5(NODE_ID_NAMESPACE, f"{template_name}/{node['name']}"))
        node.pop("webhookId", None)
    trigger = next(n for n in wf["nodes"] if n["name"] == TRIGGER)
    for rule in trigger["parameters"].setdefault("rule", {}).setdefault("interval", [{}]):
        if rule.get("field", "seconds") == "seconds":
            rule["field"] = "seconds"
            rule.setdefault("secondsInterval", POLL_SECONDS)
    return wf


def coordinate_leaks(text, coords):
    leaks = []
    for m in re.finditer(r"-?\d+\.\d{2,}", text):
        value = float(m.group())
        if any(abs(value - c) < COORD_TOLERANCE for c in coords):
            leaks.append(m.group())
    return leaks


def build(live, env):
    """Every template as (filename, text, summary). Raises before anything is
    written if any template fails a check."""
    env_secrets = {v for k, v in env.items()
                   if k in ("n8n", "clientId", "clientSecret", "n8nurl", "n8nworkflow") and v}
    # Live-only nodes' URLs (the alert Worker) must not reach a template either.
    env_secrets |= {n["parameters"]["url"] for n in live["nodes"]
                    if n["name"] in LIVE_ONLY_NODES and isinstance(n["parameters"].get("url"), str)
                    and not n["parameters"]["url"].startswith("=")}
    live_coords = set()
    live_values = real_config_values(live, live_coords)
    out = []
    for display, (filename, name) in TEMPLATES.items():
        wf = prune(copy.deepcopy(live), display)
        check(wf, filename)
        coords = set(live_coords)
        secrets = (scrub(wf, coords) | live_values | env_secrets) - {""}
        normalize(wf, name)
        settings = {k: v for k, v in (wf.get("settings") or {}).items() if k in SETTINGS_KEEP}
        doc = {"name": name, "nodes": wf["nodes"], "connections": wf["connections"], "settings": settings}
        text = json.dumps(doc, indent=4)
        leaks = [s for s in secrets if s in text] + coordinate_leaks(text, coords)
        if leaks:
            raise SystemExit(f"{filename}: refusing to write, {len(leaks)} real value(s) still present")
        fields = [a["name"] for a in config_assignments(wf)]
        out.append((filename, text, f"{len(doc['nodes'])} nodes, {len(text) // 1024} KB, "
                                    f"Config {', '.join(fields)}; checked for "
                                    f"{len(secrets) + len(coords)} real values"))
    return out


def check_committed():
    """The wiring check on the committed templates; needs no live copy or .env."""
    for display in ("tc001", "tc002"):
        filename = TEMPLATES[display][0]
        with open(os.path.join(HERE, filename), encoding="utf-8") as f:
            check(json.load(f), filename)
        print(f"{filename}: wiring OK")


def main(argv=()):
    parser = argparse.ArgumentParser(description="Generate the committed n8n templates from the live workflow copy.")
    parser.add_argument("--check", action="store_true",
                        help="only check the committed templates' wiring; write nothing")
    if parser.parse_args(argv).check:
        check_committed()
        return
    with open(SOURCE, encoding="utf-8") as f:
        live = json.load(f)
    for filename, text, summary in build(live, load_env()):
        with open(os.path.join(HERE, filename), "w", encoding="utf-8") as f:
            f.write(text)
        print(f"Wrote {filename}: {summary}")


if __name__ == "__main__":
    main(sys.argv[1:])
