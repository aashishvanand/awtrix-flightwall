"""The workflow's embedded Code-node JavaScript, run under node with mocked n8n globals.

Shared nodes come from the committed templates, so this runs in CI; the
matrix node only exists in the gitignored live copy and is skipped without it.
"""
import json
import os
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CONFIG = "Config (edit per location)"
HOME = {"HOME_LAT": 1.0, "HOME_LON": 103.0, "RADIUS_DEG": 0.15}


def code(filename, node):
    path = os.path.join(ROOT, filename)
    with open(path, encoding="utf-8") as f:
        wf = json.load(f)
    return next(n for n in wf["nodes"] if n["name"] == node)["parameters"]["jsCode"]


def run(js, nodes=None, input_=None, static=None):
    spec = {"code": js, "nodes": nodes or {}, "input": input_ or [], "staticData": static or {}}
    out = subprocess.run(["node", os.path.join(HERE, "run_code_node.js")], input=json.dumps(spec),
                         capture_output=True, text=True, check=True, timeout=30)
    data = json.loads(out.stdout)
    if "error" in data:
        raise AssertionError(data["error"])
    return [i["json"] for i in data["result"]], data["staticData"]


def opensky(icao24, callsign, lat, lon, alt_m):
    # icao24, callsign, country, t_pos, t_contact, lon, lat, baro_alt(m), on_ground, velocity(m/s), track, vrate(m/s)
    return [icao24, callsign, "X", 0, 0, lon, lat, alt_m, False, 100.0, 0, 5.0]


def fr24(icao24, callsign, lat, lon, alt_ft, frm="", to="", airline=""):
    row = [""] * 19
    row[0], row[1], row[2], row[4], row[5], row[14], row[15], row[16] = icao24.upper(), lat, lon, alt_ft, 250, 0, 0, callsign
    row[11], row[12], row[18] = frm, to, airline
    return row


def fr24_feed(*rows):
    feed = {"full_count": len(rows), "version": 4, "stats": {}}
    feed.update({f"id{i}": r for i, r in enumerate(rows)})
    return feed


T1 = "n8n_tc001_aircraft_workflow.json"
T2 = "n8n_tc002_aircraft_workflow.json"
LIVE = "n8n_aircraft_workflow.local.json"


@unittest.skipUnless(shutil.which("node"), "node not installed")
class NearestAircraft(unittest.TestCase):
    js = code(T1, "Nearest Aircraft")

    def nearest(self, os_resp, fr_resp, static=None):
        nodes = {CONFIG: [HOME], "Fetch Nearby States": [os_resp], "Fetch Nearby States (FR24)": [fr_resp]}
        out, sd = run(self.js, nodes, static=static)
        return out[0], sd

    def test_altitude_normalized_to_feet(self):
        out, _ = self.nearest({"time": 1, "states": [opensky("abc123", "SIA12 ", 1.01, 103.0, 1000)]},
                              fr24_feed())
        self.assertEqual((out["state"], out["altitudeFt"], out["callsign"]), ("AIRCRAFT", 3281, "SIA12"))
        self.assertNotIn("altitude", out)
        out, _ = self.nearest({"error": "down"}, fr24_feed(fr24("def456", "qtr9", 1.01, 103.0, 3000)))
        self.assertEqual((out["source"], out["altitudeFt"], out["callsign"]), ("fr24", 3000, "QTR9"))

    def test_outage_is_not_empty_sky(self):
        static = {"tc001Push": {"sig": "s", "at": 1}, "lastShownKey": "abc"}
        out, sd = self.nearest({"error": "timeout"}, {"error": "timeout"}, static)
        self.assertEqual((out["found"], out["state"], out["alert"]), (False, "UPSTREAM_ERROR", False))
        self.assertEqual(sd["tc001Push"], {"sig": "s", "at": 1})  # display state untouched
        self.assertEqual(sd["lastShownKey"], "abc")

    def test_outage_alerts_once_after_ten_polls(self):
        sd, alerts = {}, []
        for _ in range(12):
            out, sd = self.nearest({"error": "x"}, {"error": "x"}, sd)
            alerts.append(out["alert"])
        self.assertEqual(alerts.count(True), 1)
        self.assertTrue(alerts[9])

    def test_confirmed_empty_clears(self):
        static = {"tc001Push": {"sig": "s", "at": 1}, "pendingPush": {"tc001": {}}}
        out, sd = self.nearest({"time": 1, "states": None}, {"error": "fr24 down"}, static)
        self.assertEqual(out["state"], "EMPTY")
        self.assertNotIn("tc001Push", sd)
        self.assertNotIn("pendingPush", sd)
        self.assertEqual(sd["health"]["fr24"]["failures"], 1)


ADSBDB_SIN_KUL = {"response": {"flightroute": {
    "callsign_iata": "SQ12",
    "airline": {"iata": "SQ", "icao": "SIA", "name": "Singapore Airlines"},
    "origin": {"iata_code": "SIN", "latitude": 1.36, "longitude": 103.99},
    "destination": {"iata_code": "KUL", "latitude": 2.75, "longitude": 101.71},
}}}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class CompareRoutes(unittest.TestCase):
    js = code(T1, "Compare Routes")

    def compare(self, nearest, adsbdb, feed):
        nodes = {"Nearest Aircraft": [nearest], "Lookup Route (adsbdb)": [adsbdb],
                 "Fetch Nearby States (FR24)": [feed]}
        return run(self.js, nodes)[0][0]

    near_sin = {"callsign": "SIA12", "icao24": "abc123", "lat": 1.3, "lon": 103.9}

    def test_fr24_route_disagreeing_drops_adsbdb_flight_number(self):
        out = self.compare(self.near_sin, ADSBDB_SIN_KUL,
                           fr24_feed(fr24("abc123", "SIA12", 1.3, 103.9, 9000, "SIN", "BKK", "SIA")))
        self.assertEqual((out["trustedSource"], out["match"], out["callsignIata"]), ("fr24", False, None))
        self.assertEqual(out["adsbdbCallsignIata"], "SQ12")

    def test_agreeing_or_plausible_keeps_flight_number(self):
        out = self.compare(self.near_sin, ADSBDB_SIN_KUL,
                           fr24_feed(fr24("abc123", "SIA12", 1.3, 103.9, 9000, "SIN", "KUL", "SIA")))
        self.assertEqual((out["match"], out["callsignIata"]), (True, "SQ12"))
        out = self.compare(self.near_sin, ADSBDB_SIN_KUL, fr24_feed())
        self.assertEqual((out["trustedSource"], out["callsignIata"]), ("adsbdb-plausible", "SQ12"))

    def test_fr24_matched_by_icao24_before_callsign(self):
        feed = fr24_feed(fr24("zzz999", "SIA12", 1.3, 103.9, 9000, "XXX", "YYY"),
                         fr24("ABC123", " sia12", 1.3, 103.9, 9000, "SIN", "KUL"))
        out = self.compare(self.near_sin, {"response": "unknown callsign"}, feed)
        self.assertEqual(out["fr24"], {"from": "SIN", "to": "KUL"})
        out = self.compare({**self.near_sin, "icao24": None}, {"response": "unknown callsign"},
                           fr24_feed(fr24("ABC123", " sia12 ", 1.3, 103.9, 9000, "SIN", "KUL")))
        self.assertEqual(out["fr24"], {"from": "SIN", "to": "KUL"})

    def test_en_route_overflight_is_plausible(self):
        sin_lhr = {"response": {"flightroute": {
            "callsign_iata": "SQ322", "airline": {"iata": "SQ", "icao": "SIA"},
            "origin": {"iata_code": "SIN", "latitude": 1.36, "longitude": 103.99},
            "destination": {"iata_code": "LHR", "latitude": 51.47, "longitude": -0.45},
        }}}
        # Points 20% and 50% along the SIN-LHR great circle (Bay of Bengal,
        # Afghanistan), thousands of km from either airport; the first nudged
        # ~55 km off track.
        on_track = {"callsign": "SIA322", "icao24": None, "lat": 17.24, "lon": 91.69}
        for lat, lon in ((17.24, 91.69), (37.84, 68.45)):
            out = self.compare({**on_track, "lat": lat, "lon": lon}, sin_lhr, fr24_feed())
            self.assertEqual(out["trustedSource"], "adsbdb-plausible", (lat, lon))
        out = self.compare({**on_track, "lat": 19.0}, sin_lhr, fr24_feed())  # ~250 km off track
        self.assertEqual(out["trustedSource"], "none")
        off_track = {**on_track, "lat": -30.0, "lon": 140.0}  # Australia
        out = self.compare(off_track, sin_lhr, fr24_feed())
        self.assertEqual((out["trustedSource"], out["callsignIata"]), ("none", None))

    def test_skip_only_when_no_source_available(self):
        out = self.compare(self.near_sin, {"error": "timeout"}, fr24_feed())
        self.assertTrue(out["skip"])
        out = self.compare(self.near_sin, {"response": "unknown callsign"}, fr24_feed())
        self.assertFalse(out["skip"])


ICON_ROWS = [{"code": "00", "icao": "", "iata": "", "icon8": "ZZ8", "icon16": "ZZ16"},
             {"code": "sq", "icao": "sia", "iata": "sq", "icon8": "", "icon16": ""}]
CMP = {"skip": False, "airlineIcao": "sia", "airlineIata": "sq", "trustedRoute": {"from": "SIN", "to": "KUL"},
       "callsignIata": None}
NEAREST = {"callsign": "SIA12", "key": "abc123"}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class BuildAndRecordPush(unittest.TestCase):
    build1 = code(T1, "Build Payload")
    build2 = code(T2, "Build Payload TC002")
    record1 = code(T1, "Record Push (TC001)")

    def nodes(self):
        return {"Nearest Aircraft": [NEAREST], "Compare Routes": [CMP], "Lookup Icon": ICON_ROWS}

    def test_empty_icon_column_falls_back_to_generic(self):
        out, _ = run(self.build1, self.nodes())
        self.assertEqual(out[0]["payload"]["icon"], "data:image/gif;base64,ZZ8")
        out, _ = run(self.build2, self.nodes())
        icon = next(r for r in out[0]["layout"]["regions"] if r["id"] == "icon")
        self.assertEqual(icon["icon"], "data:image/gif;base64,ZZ16")
        self.assertEqual(out[0]["layout"]["regions"][1]["text"], "SIA12")  # ATC callsign, not adsbdb's

    def test_dedupe_committed_only_after_success(self):
        out, sd = run(self.build1, self.nodes())
        self.assertTrue(out[0]["changed"])
        self.assertNotIn("tc001Push", sd)
        self.assertIn("tc001", sd["pendingPush"])

        failed, sd_fail = run(self.record1, {"Nearest Aircraft": [NEAREST]}, [{"error": {"message": "EHOSTUNREACH"}}],
                              json.loads(json.dumps(sd)))
        self.assertEqual(failed, [])
        self.assertNotIn("tc001Push", sd_fail)
        self.assertEqual(sd_fail["health"]["tc001"]["failures"], 1)
        again, _ = run(self.build1, self.nodes(), static=sd_fail)
        self.assertTrue(again[0]["changed"])  # retried on the very next poll

        ok, sd_ok = run(self.record1, {"Nearest Aircraft": [NEAREST]}, [{"data": "OK"}], sd)
        self.assertEqual(ok, [])
        self.assertEqual(sd_ok["tc001Push"]["sig"], sd["pendingPush"]["tc001"]["sig"])
        self.assertEqual(sd_ok["health"]["tc001"]["lastPushedKey"], "abc123")
        same, _ = run(self.build1, self.nodes(), static=sd_ok)
        self.assertFalse(same[0]["changed"])

    def test_push_failure_alert_and_recovery(self):
        sd, alerts = {}, []
        for _ in range(11):
            out, sd = run(self.record1, {"Nearest Aircraft": [NEAREST]}, [{"error": {"message": "down"}}], sd)
            alerts += out
        self.assertEqual(len(alerts), 1)
        self.assertIn("10 pushes in a row failed", alerts[0]["alertMessage"])
        out, sd = run(self.record1, {"Nearest Aircraft": [NEAREST]}, [{}], sd)
        self.assertIn("working again", out[0]["alertMessage"])
        self.assertEqual(sd["health"]["tc001"]["failures"], 0)


@unittest.skipUnless(shutil.which("node") and os.path.exists(os.path.join(ROOT, LIVE)),
                     "node or the gitignored live workflow copy not present")
class Matrix(unittest.TestCase):
    def test_altitude_not_converted_twice(self):
        js = code(LIVE, "Build Payload (Matrix64)")
        nodes = {"Nearest Aircraft": [{**NEAREST, "altitudeFt": 3000, "lat": 1.3, "lon": 103.9}],
                 "Compare Routes": [{**CMP, "trustedSource": "fr24", "match": False}],
                 "Lookup Route (adsbdb)": [ADSBDB_SIN_KUL],
                 "Lookup Aircraft (adsbdb)": [{"response": "unknown aircraft"}],
                 "Lookup Icon": ICON_ROWS}
        out, _ = run(js, nodes)
        self.assertEqual((out[0]["altitudeFt"], out[0]["flight"]), (3000, "SIA12"))


if __name__ == "__main__":
    unittest.main()
