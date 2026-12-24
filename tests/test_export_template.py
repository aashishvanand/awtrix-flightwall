"""export_template.py: Config parsing, pruning, wiring checks, scrubbing."""
import copy
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import export_template as et  # noqa: E402

CFG = et.CONFIG
C = f"$('{CFG}').first().json"
LAT, LON = 12.345678, 98.765432


def node(name, params, type_="n8n-nodes-base.code", **extra):
    return {"id": f"id-{name}", "name": name, "type": type_, "typeVersion": 1,
            "position": [0, 0], "parameters": params, **extra}


def link(*names):
    return [{"node": n, "type": "main", "index": 0} for n in names]


def workflow():
    """A minimal combined workflow shaped like the live one."""
    nodes = [
        node(et.TRIGGER, {"rule": {"interval": [{"field": "seconds"}]}}, "n8n-nodes-base.scheduleTrigger",
             webhookId="hook-1"),
        node(CFG, {"assignments": {"assignments": [
            {"name": "HOME_LAT", "value": LAT}, {"name": "HOME_LON", "value": LON},
            {"name": "RADIUS_DEG", "value": 0.15}, {"name": "CLOCK_IP", "value": "10.9.8.7"},
            {"name": "CLOCK2_IP", "value": "10.9.8.6"}, {"name": "MATRIX_IP", "value": "10.9.8.5"},
        ]}}, "n8n-nodes-base.set"),
        node("Fetch", {"url": f"=https://x/?lat={{{{ {C}.HOME_LAT - {C}['RADIUS_DEG'] }}}}"}),
        node("Nearest Aircraft", {"jsCode": f"const cfg = {C};\nreturn cfg.HOME_LON + cfg[\"HOME_LAT\"];"}),
        node("Lookup Icon", {"dataTableId": {"__rl": True, "mode": "id", "value": "tableid123"}},
             "n8n-nodes-base.dataTable"),
        node("Build Payload", {"jsCode": "return [];"}),
        node("Push to Clock", {"url": f"=http://{{{{ {C}.CLOCK_IP }}}}/api"},
             credentials={"httpBasicAuth": {"id": "cred42", "name": "Clock"}}),
        node("Build Payload TC002", {"jsCode": "return [];"}),
        node("Push to Clock 2 (TC002)", {"url": f"=http://{{{{ {C}.CLOCK2_IP }}}}/api"}),
        node("Build Payload (Matrix64)", {"jsCode": "return [];"}),
        node("Push to Matrix", {"url": f"=http://{{{{ {C}.MATRIX_IP }}}}/api"}),
    ]
    connections = {
        et.TRIGGER: {"main": [link(CFG)]},
        CFG: {"main": [link("Fetch")]},
        "Fetch": {"main": [link("Nearest Aircraft")]},
        "Nearest Aircraft": {"main": [link("Lookup Icon")]},
        "Lookup Icon": {"main": [link("Build Payload", "Build Payload TC002", "Build Payload (Matrix64)")]},
        "Build Payload": {"main": [link("Push to Clock")]},
        "Build Payload TC002": {"main": [link("Push to Clock 2 (TC002)")]},
        "Build Payload (Matrix64)": {"main": [link("Push to Matrix")]},
    }
    settings = {"executionOrder": "v1", "executionTimeout": 25, "errorWorkflow": "wf-secret-id"}
    return {"name": "live", "nodes": nodes, "connections": connections, "settings": settings}


NO_EDITS = {"tc001": [], "tc002": [], "matrix": []}
# Fixed set, independent of whether the Mini Flightwall checkout is present.
ALL_TEMPLATES = {"tc001": ("t1.json", "T1"), "tc002": ("t2.json", "T2"), "matrix": ("m.json", "M")}


def refs(text):
    return et.config_refs(node("n", {"jsCode": text}))


class ConfigRefs(unittest.TestCase):
    def test_dot_bracket_and_whitespace(self):
        self.assertEqual(refs(f"{C}.A + {C}['B'] + {C}[\"C\"]"), {"A", "B", "C"})
        self.assertEqual(refs(f"$( '{CFG}' ) . first( ) . json . D"), {"D"})
        self.assertEqual(refs(f"$(\"{CFG}\").item.json.E + $(`{CFG}`).all()[0].json.F"), {"E", "F"})

    def test_alias(self):
        self.assertEqual(refs(f"const cfg = {C};\nx(cfg.A, cfg['B']);"), {"A", "B"})

    def test_destructuring(self):
        self.assertEqual(refs(f"const {{ A, B: b, C = 1 }} = {C};"), {"A", "B", "C"})

    def test_unparseable_forms_fail_closed(self):
        for text in [
            f"$node[\"{CFG}\"].json.A",
            f"const cfg = {C};\nfn(cfg);",                 # alias escapes
            f"const cfg = {C};\nconst k='A'; cfg[k];",     # computed key
            f"const all = $('{CFG}').all();",              # not a field access
            f"const {{ ...rest }} = {C};",
        ]:
            with self.subTest(text=text), self.assertRaises(SystemExit):
                refs(text)

    def test_unrelated_text_ignored(self):
        self.assertEqual(refs("const cfgX = 1; return cfgX;"), set())

    def test_implicit_json_reader_after_config(self):
        wf = workflow()
        next(n for n in wf["nodes"] if n["name"] == "Fetch")["parameters"]["url"] = "={{ $json.HOME_LAT }}"
        self.assertEqual(et.implicit_config_readers(wf), ["Fetch"])


class PruneAndCheck(unittest.TestCase):
    def setUp(self):
        for name, value in (("TEMPLATE_EDITS", NO_EDITS), ("TEMPLATES", ALL_TEMPLATES)):
            patcher = mock.patch.object(et, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_prune_keeps_bracket_referenced_field(self):
        wf = et.prune(workflow(), "tc001")
        fields = {a["name"] for a in et.config_assignments(wf)}
        self.assertEqual(fields, {"HOME_LAT", "HOME_LON", "RADIUS_DEG", "CLOCK_IP"})
        et.check(wf, "t")

    def test_dangling_target_and_source(self):
        wf = et.prune(workflow(), "tc001")
        bad = copy.deepcopy(wf)
        bad["connections"]["Fetch"]["main"][0].append({"node": "Ghost", "type": "main", "index": 0})
        with self.assertRaisesRegex(SystemExit, "missing node 'Ghost'"):
            et.check(bad, "t")
        bad = copy.deepcopy(wf)
        bad["connections"]["Ghost"] = {"main": [link("Fetch")]}
        with self.assertRaisesRegex(SystemExit, "missing source node 'Ghost'"):
            et.check(bad, "t")

    def test_non_main_connections(self):
        wf = workflow()
        wf["connections"]["Nearest Aircraft"]["ai_tool"] = [link("Push to Matrix")]
        pruned = et.prune(wf, "tc001")
        self.assertEqual(pruned["connections"]["Nearest Aircraft"]["ai_tool"], [[]])
        et.check(pruned, "t")

    def test_unreachable_node(self):
        wf = et.prune(workflow(), "tc001")
        wf["nodes"].append(node("Orphan", {"jsCode": "return [];"}))
        with self.assertRaisesRegex(SystemExit, "Orphan is unreachable"):
            et.check(wf, "t")


class BuildTemplates(unittest.TestCase):
    def setUp(self):
        for name, value in (("TEMPLATE_EDITS", NO_EDITS), ("TEMPLATES", ALL_TEMPLATES)):
            patcher = mock.patch.object(et, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_scrubbed_deterministic_and_normalized(self):
        first = et.build(workflow(), {"n8n": "apikey-secret"})
        second = et.build(workflow(), {"n8n": "apikey-secret"})
        self.assertEqual(first, second)
        for filename, text, _ in first:
            for real in ("10.9.8", "tableid123", "cred42", "wf-secret-id", "hook-1", "id-Fetch", "12.345"):
                self.assertNotIn(real, text, filename)
            doc = json.loads(text)
            trigger = next(n for n in doc["nodes"] if n["name"] == et.TRIGGER)
            self.assertEqual(trigger["parameters"]["rule"]["interval"][0]["secondsInterval"], 30)
            self.assertNotIn("errorWorkflow", doc["settings"])

    def test_coordinate_leak_in_any_format(self):
        wf = workflow()
        next(n for n in wf["nodes"] if n["name"] == "Build Payload")["parameters"]["jsCode"] = \
            "const home = [12.3457, 0];"  # rounded copy of HOME_LAT
        with self.assertRaisesRegex(SystemExit, "refusing to write"):
            et.build(wf, {})

    def test_bearing_window_reset_to_off(self):
        wf = workflow()
        et.config_assignments(wf).extend([{"name": "BEARING_MIN_DEG", "value": 45}, {"name": "BEARING_MAX_DEG", "value": 135}])
        next(n for n in wf["nodes"] if n["name"] == "Nearest Aircraft")["parameters"]["jsCode"] += \
            f"\nconst b = [{C}.BEARING_MIN_DEG, {C}.BEARING_MAX_DEG];"
        for filename, text, _ in et.build(wf, {}):
            fields = {a["name"]: a["value"] for a in et.config_assignments(json.loads(text))}
            self.assertEqual((fields["BEARING_MIN_DEG"], fields["BEARING_MAX_DEG"], fields["RADIUS_DEG"]), (0, 360, 0.15), filename)

    def test_other_displays_value_in_a_kept_node_stops_export(self):
        wf = workflow()
        next(n for n in wf["nodes"] if n["name"] == "Build Payload")["parameters"]["jsCode"] = \
            "// same as on 10.9.8.6\nreturn [];"  # TC002's IP in a TC001-only node
        with self.assertRaisesRegex(SystemExit, "t1.json: refusing to write"):
            et.build(wf, {})

    def test_coordinate_check_ignores_unrelated_numbers(self):
        self.assertEqual(et.coordinate_leaks("12.0 0.15 123.4567 2.345678", {LAT, LON}), [])
        self.assertEqual(et.coordinate_leaks("x=-12.34", {-12.345}), ["-12.34"])

    def test_nothing_written_if_second_template_fails(self):
        wf = workflow()
        # Break only the TC002 branch.
        wf["connections"]["Build Payload TC002"]["main"][0].append({"node": "Ghost", "type": "main", "index": 0})
        d = tempfile.mkdtemp()
        src = os.path.join(d, "live.json")
        with open(src, "w") as f:
            json.dump(wf, f)
        with mock.patch.object(et, "SOURCE", src), mock.patch.object(et, "HERE", d), \
                mock.patch.object(et, "load_env", return_value={}):
            with self.assertRaisesRegex(SystemExit, "Ghost"):
                et.main()
        self.assertEqual(os.listdir(d), ["live.json"])  # TC001 passed, but wasn't written either


class CommittedTemplates(unittest.TestCase):
    def test_check_writes_nothing(self):
        with mock.patch.object(et, "SOURCE", "/nonexistent"), mock.patch("builtins.print") as out:
            et.main(["--check"])
        self.assertEqual(out.call_count, 2)


@unittest.skipUnless(os.path.exists(et.SOURCE), "live workflow copy not present (gitignored)")
class LiveWorkflow(unittest.TestCase):
    def test_committed_templates_are_current(self):
        with open(et.SOURCE, encoding="utf-8") as f:
            live = json.load(f)
        for filename, text, _ in et.build(live, et.load_env()):
            with open(os.path.join(et.HERE, filename), encoding="utf-8") as f:
                self.assertEqual(f.read(), text, f"{filename} is stale -- run export_template.py")


if __name__ == "__main__":
    unittest.main()
