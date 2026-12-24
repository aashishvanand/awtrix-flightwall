"""The workflow's embedded Code-node JavaScript, run under node with mocked n8n globals.

Shared nodes come from the committed templates, so this runs in CI; the
matrix node only exists in the gitignored live copy and is skipped without it.
"""
import json
import os
import shutil
import subprocess
import time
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


def run(js, nodes=None, input_=None, static=None, http=None, want_requests=False, prev=None):
    spec = {"code": js, "nodes": nodes or {}, "input": input_ or [], "staticData": static or {}, "http": http or {},
            "prev": prev}
    out = subprocess.run(["node", os.path.join(HERE, "run_code_node.js")], input=json.dumps(spec),
                         capture_output=True, text=True, check=True, timeout=30)
    data = json.loads(out.stdout)
    if "error" in data:
        raise AssertionError(data["error"])
    result = [i["json"] for i in data["result"]], data["staticData"]
    return result + (data["requests"],) if want_requests else result


def opensky(icao24, callsign, lat, lon, alt_m, squawk=None, seen=0):
    # icao24, callsign, country, t_pos, t_contact, lon, lat, baro_alt(m), on_ground, velocity(m/s), track, vrate(m/s),
    # sensors, geo_alt(m), squawk
    return [icao24, callsign, "X", seen, seen, lon, lat, alt_m, False, 100.0, 0, 5.0, None, alt_m, squawk]


def fr24(icao24, callsign, lat, lon, alt_ft, frm="", to="", airline="", squawk="", seen=""):
    row = [""] * 19
    row[0], row[1], row[2], row[4], row[5], row[14], row[15], row[16] = icao24.upper(), lat, lon, alt_ft, 250, 0, 0, callsign
    row[6], row[10], row[11], row[12], row[18] = squawk, seen, frm, to, airline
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
        static = {"tc001Push": {"sig": "s", "at": 1}, "shownAt": {"abc": 5}}
        out, sd = self.nearest({"error": "timeout"}, {"error": "timeout"}, static)
        self.assertEqual((out["found"], out["state"], out["alerts"]), (False, "UPSTREAM_ERROR", []))
        self.assertEqual(sd["tc001Push"], {"sig": "s", "at": 1})  # display state untouched
        self.assertEqual(sd["shownAt"], {"abc": 5})

    def test_outage_alerts_once_after_ten_polls(self):
        sd, alerts = {}, []
        for _ in range(12):
            out, sd = self.nearest({"error": "x"}, {"error": "x"}, sd)
            alerts.append(out["alerts"])
        self.assertEqual([len(a) for a in alerts], [0] * 9 + [1, 0, 0])
        out, sd = self.nearest({"error": "x"}, fr24_feed(), sd)
        self.assertEqual([(a["alertSource"], a["alertRecovered"]) for a in out["alerts"]], [("position feeds", True)])
        self.assertEqual(out["alerts"][0]["alertMessage"], "FR24 is answering again.")

    def test_one_feed_down_alerts_once_and_on_recovery(self):
        os_ok, fr_ok, down = {"time": 1, "states": None}, fr24_feed(), {"error": "x"}
        for name, label, bad in (("fr24", "FR24", (os_ok, down)), ("opensky", "OpenSky", (down, fr_ok))):
            with self.subTest(name):
                sd = {"health": {name: {"failures": 58}}}
                seen = []
                for _ in range(4):  # polls 59 to 62
                    out, sd = self.nearest(*bad, sd)
                    seen.append([a["alertSource"] for a in out["alerts"]])
                self.assertEqual(seen, [[], [label], [], []])
                out, sd = self.nearest(os_ok, fr_ok, sd)
                self.assertEqual([(a["alertSource"], a["alertRecovered"]) for a in out["alerts"]], [(label, True)])
                out, sd = self.nearest(os_ok, fr_ok, sd)
                self.assertEqual(out["alerts"], [])

    def test_both_down_does_not_add_single_feed_alerts(self):
        sd = {"health": {"fr24": {"failures": 80}, "opensky": {"failures": 80}, "upstream": {"failures": 80}}}
        out, _ = self.nearest({"error": "x"}, {"error": "x"}, sd)
        self.assertEqual(out["alerts"], [])

    def test_old_positions_dropped(self):
        now = 1_800_000_000
        old_near, fresh_far = 1.01, 1.05
        out, _ = self.nearest({"time": now, "states": [opensky("aaa111", "OLD1", old_near, 103.0, 1000, seen=now - 91),
                                                       opensky("bbb222", "NEW1", fresh_far, 103.0, 1000, seen=now - 89)]},
                              fr24_feed())
        self.assertEqual(out["callsign"], "NEW1")
        # FR24, aged by its own newest row while OpenSky is down...
        rows = (fr24("aaa111", "OLD1", old_near, 103.0, 3000, squawk="7700", seen=now - 840),
                fr24("bbb222", "NEW1", fresh_far, 103.0, 3000, seen=now))
        out, _ = self.nearest({"error": "x"}, fr24_feed(*rows))
        self.assertEqual((out["callsign"], out["emergency"]), ("NEW1", False))
        # ...and by OpenSky's time otherwise, so a lone old row is caught too.
        out, _ = self.nearest({"time": now, "states": None}, fr24_feed(rows[0]))
        self.assertEqual(out["state"], "EMPTY")
        # A stale FR24 row's squawk doesn't stick to a fresh OpenSky position.
        out, _ = self.nearest({"time": now, "states": [opensky("aaa111", "OLD1", 1.01, 103.0, 1000, seen=now)]},
                              fr24_feed(rows[0]))
        self.assertEqual((out["callsign"], out["squawk"]), ("OLD1", None))

    def test_rotation_radius_from_config(self):
        states = {"time": 1, "states": [opensky("aaa111", "A1", 1.01, 103.0, 1000), opensky("bbb222", "B1", 1.05, 103.0, 1000)]}
        for radius, pool in ((3, 1), (8, 2), (None, 2), (-1, 2), ("x", 2)):  # B1 is ~5.6 km out
            nodes = {CONFIG: [{**HOME, "ROTATION_RADIUS_KM": radius}], "Fetch Nearby States": [states],
                     "Fetch Nearby States (FR24)": [fr24_feed()]}
            self.assertEqual(len(run(self.js, nodes)[0][0]["livePool"]), pool, radius)

    def test_rotation_shows_everyone_while_two_swap_places(self):
        sd, shown = {}, []
        for i in range(12):
            a, b = (1.01, 1.02) if i % 2 else (1.02, 1.01)
            out, sd = self.nearest({"time": 1, "states": [
                opensky("aaa111", "A1", a, 103.0, 1000), opensky("bbb222", "B1", b, 103.0, 1000),
                opensky("ccc333", "C1", 1.03, 103.0, 1000)]}, fr24_feed(), sd)
            shown.append(out["callsign"])
        self.assertEqual({c: shown.count(c) for c in ("A1", "B1", "C1")}, {"A1": 4, "B1": 4, "C1": 4})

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

    def test_untrusted_record_does_not_pick_the_airline(self):
        # Near Singapore; adsbdb holds a stale Australian record for the callsign.
        stale = {"response": {"flightroute": {
            "callsign_iata": "XX543", "airline": {"iata": "XX", "icao": "XXX"},
            "origin": {"iata_code": "SYD", "latitude": -33.9, "longitude": 151.2},
            "destination": {"iata_code": "MEL", "latitude": -37.7, "longitude": 144.8}}}}
        tgw = {**self.near_sin, "callsign": "TGW543"}
        feed = fr24_feed(fr24("abc123", "TGW543", 1.3, 103.9, 9000, "SIN", "BKK", "TGW"))
        out = self.compare(tgw, stale, feed)  # FR24 and adsbdb name different airlines
        self.assertEqual((out["airlineIcao"], out["airlineIata"]), ("tgw", None))
        out = self.compare(tgw, stale, fr24_feed())  # nobody else names one
        self.assertEqual((out["airlineIcao"], out["airlineIata"]), (None, None))

    def test_untrusted_route_keeps_a_confirmed_airline(self):
        bkk = fr24("abc123", "SIA12", 1.3, 103.9, 9000, "SIN", "BKK", "SIA")
        out = self.compare(self.near_sin, ADSBDB_SIN_KUL, fr24_feed(bkk))  # same ICAO as FR24
        self.assertEqual((out["match"], out["airlineIata"]), (False, "sq"))
        out = self.compare({**self.near_sin, "lat": -30.0, "lon": 140.0}, ADSBDB_SIN_KUL, fr24_feed())
        self.assertEqual((out["trustedSource"], out["airlineIcao"], out["airlineIata"]), ("none", "sia", "sq"))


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
        return {CONFIG: [{}], "Nearest Aircraft": [NEAREST], "Compare Routes": [CMP], "Lookup Icon": ICON_ROWS}

    def test_empty_icon_column_falls_back_to_generic(self):
        out, _ = run(self.build1, self.nodes())
        self.assertEqual(out[0]["payload"]["icon"], "data:image/gif;base64,ZZ8")
        out, _ = run(self.build2, self.nodes())
        regions = {r["id"]: r for r in out[0]["layout"]["regions"]}
        self.assertEqual(set(regions), {"callsign", "route"})  # TC002: no generic tail, full-width text
        self.assertEqual((regions["callsign"]["box"], regions["route"]["box"]), ([0, 0, 52, 8], [0, 8, 52, 8]))
        self.assertEqual(regions["callsign"]["text"], "SIA12")  # ATC callsign, not adsbdb's

    def test_tc002_keeps_a_real_logo(self):
        rows = [ICON_ROWS[0], {**ICON_ROWS[1], "icon16": "SQ16"}]
        regions = run(self.build2, {**self.nodes(), "Lookup Icon": rows})[0][0]["layout"]["regions"]
        self.assertEqual((regions[0]["icon"], regions[1]["box"]), ("data:image/gif;base64,SQ16", [18, 0, 34, 8]))

    def test_display_settings_and_fallbacks(self):
        good = {"FLIGHT_COLOR": "#ff0000", "ROUTE_COLOR": " #0000FF ", "CLOCK_DURATION_S": 7, "CLOCK2_DURATION_S": 8}
        bad = {"FLIGHT_COLOR": "red", "ROUTE_COLOR": "", "CLOCK_DURATION_S": 0, "CLOCK2_DURATION_S": "x"}
        for cfg, colors, ms1, ms2 in ((good, ["#FF0000", "#0000FF"], 7000, 8000),
                                      (bad, ["#FFFFFF", "#3EE08A"], 5000, 10000), ({}, ["#FFFFFF", "#3EE08A"], 5000, 10000)):
            with self.subTest(cfg=cfg):
                p1 = run(self.build1, {**self.nodes(), CONFIG: [cfg]})[0][0]["payload"]
                p2 = run(self.build2, {**self.nodes(), CONFIG: [cfg]})[0][0]
                self.assertEqual(([t["color"] for t in p1["text"]], p1["durationMs"]), (colors, ms1))
                self.assertEqual(([r["color"] for r in p2["layout"]["regions"]], p2["durationMs"]), (colors, ms2))

    def test_tc002_repushes_unchanged_content_every_minute(self):
        now = int(time.time() * 1000)
        _, sd = run(self.build2, self.nodes())
        sig = sd["pendingPush"]["tc002"]["sig"]
        for age_s, pushes in ((50, 0), (61, 1)):
            out, _ = run(self.build2, self.nodes(), static={"tc002Push": {"sig": sig, "at": now - age_s * 1000}})
            self.assertEqual(len(out), pushes, age_s)

    def test_both_clocks_show_the_same_identifier(self):
        for iata, want in (("SQ12", "SQ12"), (None, "SIA12")):
            nodes = {**self.nodes(), "Compare Routes": [{**CMP, "callsignIata": iata}]}
            tc001 = "".join(t["text"] for t in run(self.build1, nodes)[0][0]["payload"]["text"])
            tc002 = next(r["text"] for r in run(self.build2, nodes)[0][0]["layout"]["regions"] if r["id"] == "callsign")
            self.assertEqual((tc001, tc002), (f"{want} SIN-KUL", want))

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


def fixture(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return json.load(f)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class Fr24RecordedFeed(unittest.TestCase):
    """A real feed.js response (Tokyo Haneda, recorded 2026-12-05) pins the
    unofficial FR24 field positions the parser relies on."""
    feed = fixture("fr24_feed_hnd.json")
    near_hnd = {**HOME, "HOME_LAT": 35.39, "HOME_LON": 139.80, "RADIUS_DEG": 0.3}

    def nearest(self, feed):
        nodes = {CONFIG: [self.near_hnd], "Fetch Nearby States": [{"error": "down"}],
                 "Fetch Nearby States (FR24)": [feed]}
        out, sd = run(code(T1, "Nearest Aircraft"), nodes)
        return out[0], sd

    def compare(self, nearest, feed=None):
        nodes = {"Nearest Aircraft": [nearest], "Lookup Route (adsbdb)": [{"response": "unknown callsign"}],
                 "Fetch Nearby States (FR24)": [feed or self.feed]}
        return run(code(T1, "Compare Routes"), nodes)[0][0]

    def test_recorded_rows_have_the_expected_shape(self):
        rows = [v for v in self.feed.values() if isinstance(v, list)]
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(len(r), 19)
            self.assertIsInstance(r[1], float)   # lat
            self.assertIsInstance(r[4], int)     # altitude, feet
            self.assertIn(r[14], (0, 1))         # on ground

    def test_nearest_reads_named_fields(self):
        out, sd = self.nearest(self.feed)
        self.assertEqual(out["state"], "AIRCRAFT")
        self.assertEqual((out["source"], out["callsign"], out["icao24"]), ("fr24", "JAL225", "8518ae"))
        self.assertEqual((out["altitudeFt"], out["tail"]), (11350, "JA334J"))
        self.assertEqual(sd["health"]["fr24"]["failures"], 0)

    def test_compare_uses_fr24_route_and_flight_number(self):
        out = self.compare({"callsign": "JAL225", "icao24": "8518ae", "lat": 35.391, "lon": 139.8031})
        self.assertEqual(out["trustedSource"], "fr24")
        self.assertEqual(out["trustedRoute"], {"from": "HND", "to": "KIX"})
        self.assertEqual((out["callsignIata"], out["airlineIcao"]), ("JL225", "jal"))

    def test_empty_airline_field_is_null(self):
        out = self.compare({"callsign": "JAL164", "icao24": "84c586", "lat": 35.5, "lon": 139.83})
        self.assertIsNone(out["airlineIcao"])  # field 18 is "" on this row
        self.assertEqual(out["callsignIata"], "JL164")

    def test_format_change_marks_fr24_failed(self):
        broken = {k: (v[:12] if isinstance(v, list) else v) for k, v in self.feed.items()}
        out, sd = self.nearest(broken)
        self.assertEqual(out["state"], "UPSTREAM_ERROR")  # OpenSky is down too
        self.assertEqual(sd["health"]["fr24"]["failures"], 1)
        out = self.compare({"callsign": "JAL225", "icao24": "8518ae", "lat": 35.391, "lon": 139.8031}, broken)
        self.assertIsNone(out["fr24"])

    def test_one_bad_row_is_dropped_not_fatal(self):
        feed = dict(self.feed, junk=["8518AE", "not a number"])
        out, sd = self.nearest(feed)
        self.assertEqual((out["state"], sd["health"]["fr24"]["failures"]), ("AIRCRAFT", 0))


@unittest.skipUnless(shutil.which("node"), "node not installed")
class SquawkAndBearing(unittest.TestCase):
    js = code(T1, "Nearest Aircraft")

    def nearest(self, os_states, fr_rows=(), cfg=None, static=None):
        nodes = {CONFIG: [{**HOME, **(cfg or {})}], "Fetch Nearby States": [{"time": 1, "states": list(os_states)}],
                 "Fetch Nearby States (FR24)": [fr24_feed(*fr_rows)]}
        out, sd = run(self.js, nodes, static=static)
        return out[0], sd

    def test_emergency_beats_rotation_and_distance(self):
        near = opensky("aaa111", "SIA1", 1.01, 103.0, 1000)
        far = opensky("bbb222", "SIA2", 1.05, 103.0, 1000, squawk="7700")
        for _ in range(2):  # held on every cycle, not rotated away
            out, _ = self.nearest([near, far], static={"lastShownKey": "bbb222"})
            self.assertEqual((out["key"], out["squawk"], out["emergency"]), ("bbb222", "7700", True))

    def test_squawk_from_fr24_when_opensky_has_none(self):
        out, _ = self.nearest([opensky("aaa111", "SIA1", 1.01, 103.0, 1000)],
                              [fr24("aaa111", "SIA1", 1.01, 103.0, 3000, squawk="7600")])
        self.assertEqual((out["source"], out["squawk"], out["emergency"]), ("opensky", "7600", True))

    def test_ordinary_or_malformed_squawk_is_not_emergency(self):
        for sq in ("1200", "7777", "77", None):
            out, _ = self.nearest([opensky("aaa111", "SIA1", 1.01, 103.0, 1000, squawk=sq)])
            self.assertFalse(out["emergency"])
        out, _ = self.nearest([opensky("aaa111", "SIA1", 1.01, 103.0, 1000, squawk="9999")])
        self.assertIsNone(out["squawk"])  # not octal

    def test_bearing_window(self):
        north = opensky("aaa111", "NTH1", 1.02, 103.0, 1000)   # bearing 0, closer
        east = opensky("bbb222", "EST1", 1.0, 103.03, 1000)    # bearing 90
        out, _ = self.nearest([north, east], cfg={"BEARING_MIN_DEG": 0, "BEARING_MAX_DEG": 360})
        self.assertEqual(out["key"], "aaa111")                 # off: nearest wins
        out, _ = self.nearest([north, east], cfg={"BEARING_MIN_DEG": 45, "BEARING_MAX_DEG": 135})
        self.assertEqual((out["key"], out["bearingDeg"]), ("bbb222", 90))
        out, _ = self.nearest([east, north], cfg={"BEARING_MIN_DEG": 300, "BEARING_MAX_DEG": 60})
        self.assertEqual(out["key"], "aaa111")                 # wraps through north
        out, _ = self.nearest([north, east], cfg={"BEARING_MIN_DEG": 180, "BEARING_MAX_DEG": 270})
        self.assertEqual(out["state"], "EMPTY")                # nothing in view

    def test_emergency_ignores_bearing_window(self):
        north = opensky("aaa111", "NTH1", 1.02, 103.0, 1000, squawk="7500")
        east = opensky("bbb222", "EST1", 1.0, 103.03, 1000)
        out, _ = self.nearest([north, east], cfg={"BEARING_MIN_DEG": 45, "BEARING_MAX_DEG": 135})
        self.assertEqual((out["key"], out["emergency"]), ("aaa111", True))
        out, _ = self.nearest([north], cfg={"BEARING_MIN_DEG": 180, "BEARING_MAX_DEG": 270})
        self.assertEqual(out["key"], "aaa111")


ROUTE_URL = "https://api.adsbdb.com/v0/callsign/SIA12"


@unittest.skipUnless(shutil.which("node"), "node not installed")
class LookupRouteCache(unittest.TestCase):
    js = code(T1, "Lookup Route (adsbdb)")
    nodes = {"Nearest Aircraft": [{"callsign": " sia12 "}]}

    def lookup(self, http=None, static=None):
        out, sd, reqs = run(self.js, self.nodes, static=static, http=http, want_requests=True)
        return out[0], sd, reqs

    def test_hit_is_trimmed_cached_and_reused(self):
        full = json.loads(json.dumps(ADSBDB_SIN_KUL))
        full["response"]["flightroute"]["origin"]["elevation"] = 22
        out, sd, reqs = self.lookup({ROUTE_URL: {"status": 200, "body": full}})
        self.assertEqual(reqs, [ROUTE_URL])
        route = out["response"]["flightroute"]
        self.assertEqual((route["callsign_iata"], route["origin"]["iata_code"], route["airline"]["icao"]),
                         ("SQ12", "SIN", "SIA"))
        self.assertNotIn("elevation", route["origin"])
        out2, _, reqs = self.lookup(static=sd)  # network down now: served from cache
        self.assertEqual((out2, reqs), ({**out, "cached": True}, []))

    def test_404_cached_as_unknown(self):
        out, sd, _ = self.lookup({ROUTE_URL: {"status": 404, "body": None}})
        self.assertEqual(out, {"response": "unknown callsign"})
        out, _, reqs = self.lookup(static=sd)
        self.assertEqual((out, reqs), ({"response": "unknown callsign", "cached": True}, []))

    def test_aircraft_adsbdb_answers_404_for_is_shown(self):
        route, _, _ = self.lookup({ROUTE_URL: {"status": 404, "body": None}})
        nearest = {"callsign": "SIA12", "key": "abc123", "icao24": "abc123", "lat": 1.3, "lon": 103.9}
        for feed in (fr24_feed(), {"error": "down"}):
            cmp = run(code(T1, "Compare Routes"), {"Nearest Aircraft": [nearest], "Lookup Route (adsbdb)": [route],
                                                   "Fetch Nearby States (FR24)": [feed]})[0][0]
            nodes = {CONFIG: [{}], "Nearest Aircraft": [nearest], "Compare Routes": [cmp], "Lookup Icon": ICON_ROWS}
            self.assertEqual(run(code(T1, "Build Payload"), nodes)[0][0]["payload"]["text"], [{"text": "SIA12", "color": "#FFFFFF"}])

    def test_network_error_not_cached(self):
        out, sd, _ = self.lookup()
        self.assertIn("error", out)
        self.assertEqual(sd["adsbdbRoute"], {})

    def test_expired_entries_dropped(self):
        static = {"adsbdbRoute": {"SIA12": {"exp": 1, "body": ADSBDB_SIN_KUL}}}
        out, sd, reqs = self.lookup(static=static)
        self.assertEqual(reqs, [ROUTE_URL])  # expired, so fetched again (and failed offline)
        self.assertIn("error", out)
        self.assertNotIn("SIA12", sd["adsbdbRoute"])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TrackHealth(unittest.TestCase):
    js = code(T1, "Track Health")
    DOWN = {"error": {"message": "connect EHOSTUNREACH"}}

    def track(self, prev, item, static=None):
        return run(self.js, input_=[item], static=static, prev=prev)

    def test_alert_once_then_recovery(self):
        for prev, key in (("Lookup Route (adsbdb)", "adsbdb"), ("Lookup Icon", "icons"), ("Clear Clock", "tc001Clear")):
            with self.subTest(prev):
                sd = {"health": {key: {"failures": 8, "failingSince": 1}}}
                counts = []
                for _ in range(4):
                    out, sd = self.track(prev, self.DOWN, sd)
                    counts.append(len(out))
                self.assertEqual(counts, [0, 1, 0, 0])
                out, sd = self.track(prev, {}, sd)
                self.assertTrue(out[0]["alertRecovered"])
                self.assertEqual(self.track(prev, {}, sd)[0], [])

    def test_short_burst_does_not_alert(self):
        sd = {}
        for _ in range(12):  # ten in a row, but within seconds
            out, sd = self.track("Lookup Icon", self.DOWN, sd)
            self.assertEqual(out, [])
        self.assertEqual(sd["health"]["icons"]["failures"], 12)

    def test_cached_route_says_nothing_about_adsbdb(self):
        static = {"health": {"adsbdb": {"failures": 5, "failingSince": 1}}}
        _, sd = self.track("Lookup Route (adsbdb)", {"response": "unknown callsign", "cached": True}, static)
        self.assertEqual(sd["health"]["adsbdb"]["failures"], 5)

    def test_clearing_an_already_cleared_clock_is_fine(self):
        for err in ({"message": "404 - not found"}, {"message": "x", "httpCode": "404"},
                    {"message": "Request failed with status code 404"}):
            _, sd = self.track("Clear Clock", {"error": err})
            self.assertEqual(sd["health"]["tc001Clear"]["failures"], 0)

    def test_matrix_clear_404_is_a_failure(self):
        # Its /api/clear always answers 200, so a 404 is the wrong device or firmware.
        _, sd = self.track("Clear Matrix", {"error": {"message": "404 - not found", "httpCode": "404"}})
        self.assertEqual(sd["health"]["matrixClear"]["failures"], 1)

    def test_feed_alerts_reach_health_alert(self):
        alert = {"alert": True, "alertSource": "FR24", "alertMessage": "m"}
        out, _ = self.track("Nearest Aircraft", {"found": True, "alerts": [alert]})
        self.assertEqual(out, [alert])
        self.assertEqual(run(code(T1, "Health Alert"), input_=out)[0][0]["source"], "FR24")
        self.assertEqual(self.track("Nearest Aircraft", {"found": True, "alerts": []})[0], [])

    def test_wired_in_both_templates(self):
        for filename, clear in ((T1, "Clear Clock"), (T2, "Clear Clock 2 (TC002)")):
            with open(os.path.join(ROOT, filename), encoding="utf-8") as f:
                conns = json.load(f)["connections"]
            for src in ("Nearest Aircraft", "Lookup Route (adsbdb)", "Lookup Icon", clear):
                self.assertIn("Track Health", [c["node"] for c in conns[src]["main"][0]], (filename, src))
            self.assertEqual(conns["Track Health"]["main"][0][0]["node"], "Health Alert")
            self.assertIn(f"'{clear}'", code(filename, "Track Health"))


@unittest.skipUnless(shutil.which("node") and os.path.exists(os.path.join(ROOT, LIVE)),
                     "node or the gitignored live workflow copy not present")
class MatrixSquawk(unittest.TestCase):
    def build(self, **nearest):
        nodes = {"Nearest Aircraft": [{**NEAREST, "lat": 1.3, "lon": 103.9, **nearest}],
                 "Compare Routes": [{**CMP, "trustedSource": "fr24", "match": False}],
                 "Lookup Route (adsbdb)": [ADSBDB_SIN_KUL],
                 "Lookup Aircraft (adsbdb)": [{"response": "unknown aircraft"}],
                 "Lookup Icon": ICON_ROWS}
        return run(code(LIVE, "Build Payload (Matrix64)"), nodes)[0][0]

    def test_squawk_only_sent_for_emergencies(self):
        self.assertEqual(self.build(squawk="7700", emergency=True)["squawk"], "7700")
        self.assertNotIn("squawk", self.build(squawk="1200", emergency=False))


@unittest.skipUnless(shutil.which("node") and os.path.exists(os.path.join(ROOT, LIVE)),
                     "node or the gitignored live workflow copy not present")
class MatrixEtaAndOverhead(unittest.TestCase):
    def build(self, cmp=None, **nearest):
        nodes = {"Nearest Aircraft": [{**NEAREST, "lat": 1.36, "lon": 103.99, **nearest}],
                 "Compare Routes": [{**CMP, "trustedSource": "adsbdb-plausible", "match": None, **(cmp or {})}],
                 "Lookup Route (adsbdb)": [ADSBDB_SIN_KUL],
                 "Lookup Aircraft (adsbdb)": [{"response": "unknown aircraft"}],
                 "Lookup Icon": ICON_ROWS}
        return run(code(LIVE, "Build Payload (Matrix64)"), nodes)[0][0]

    def test_eta_from_remaining_distance_and_speed(self):
        out = self.build(speedKt=300)  # at SIN, ~297 km to KUL at 555.6 km/h
        self.assertEqual(out["progress"], 0)
        self.assertAlmostEqual(out["etaMin"], 32, delta=1)

    def test_no_eta_when_slow_or_unknown_speed_or_no_coordinates(self):
        self.assertNotIn("etaMin", self.build(speedKt=40))
        self.assertNotIn("etaMin", self.build(speedKt=None))
        fr24_only = self.build(cmp={"trustedSource": "fr24", "match": False}, speedKt=300)
        self.assertNotIn("etaMin", fr24_only)  # FR24 route: codes only, no airport positions

    def test_overhead_within_3km(self):
        self.assertTrue(self.build(distanceKm=2.9)["overhead"])
        self.assertNotIn("overhead", self.build(distanceKm=3.1))
        self.assertNotIn("overhead", self.build())


def matrix_payload(key, **extra):
    return {"id": key, "flight": key.upper(), "altitudeFt": 1000, "speedKt": 200, "verticalRateFpm": 0,
            "airline": "Air", "originCode": "SIN", "destCode": "KUL", "iconData": "A" * 1536,
            "make": "Airbus", "modelShort": "A320", "tail": "9V-AAA", **extra}


def live(key, dist, **extra):
    return {"key": key, "lat": 1.36, "lon": 103.99, "distanceKm": dist, "altitudeFt": 5000,
            "speedKt": 300, "verticalRateFpm": -800, "squawk": None, **extra}


@unittest.skipUnless(shutil.which("node") and os.path.exists(os.path.join(ROOT, LIVE)),
                     "node or the gitignored live workflow copy not present")
class MatrixPlaylist(unittest.TestCase):
    @classmethod
    def setUpClass(cls):  # not at import: the live copy is absent in CI
        cls.js = code(LIVE, "Build Playlist (Matrix64)")

    def build(self, built, pool, static=None):
        nodes = {"Nearest Aircraft": [{"key": built["id"], "livePool": pool}]}
        out, sd = run(self.js, nodes, input_=[built], static=static)
        return out[0], sd

    def test_accumulates_across_polls_nearest_first(self):
        sd = {}
        route = {"o": [1.36, 103.99], "d": [2.75, 101.71]}
        _, sd = self.build(matrix_payload("a", _route=route), [live("a", 5), live("b", 2)], sd)
        out, sd = self.build(matrix_payload("b"), [live("a", 2.5), live("b", 6)], sd)
        self.assertEqual([x["id"] for x in out["aircraft"]], ["a", "b"])  # re-sorted by this poll's distance
        a = out["aircraft"][0]
        # Refreshed from this poll's position, not the stored payload:
        self.assertEqual((a["altitudeFt"], a["speedKt"], a["verticalRateFpm"]), (5000, 300, -800))
        self.assertTrue(a["overhead"])
        self.assertEqual(a["progress"], 0)
        self.assertAlmostEqual(a["etaMin"], 32, delta=1)
        self.assertNotIn("_route", a)
        self.assertEqual(set(out), {"aircraft"})  # no top-level copy
        self.assertEqual(out["aircraft"][1]["altitudeFt"], 1000)  # just built: as built

    def test_drops_aircraft_that_left_or_went_stale(self):
        static = {"matrixPlaylist": {
            "gone": {"at": 10 ** 13, "payload": matrix_payload("gone")},
            "old": {"at": 1, "payload": matrix_payload("old")},
        }}
        out, sd = self.build(matrix_payload("a"), [live("a", 1), live("old", 2)], static)
        self.assertEqual([x["id"] for x in out["aircraft"]], ["a"])
        self.assertEqual(set(sd["matrixPlaylist"]), {"a"})

    def test_capped_at_six_and_keeps_the_winner(self):
        now_ms = 10 ** 13  # far future: never stale in this test
        static = {"matrixPlaylist": {k: {"at": now_ms, "payload": matrix_payload(k)} for k in "bcdefg"}}
        pool = [live(k, i + 1) for i, k in enumerate("bcdefg")] + [live("w", 9)]
        out, _ = self.build(matrix_payload("w"), pool, static)
        ids = [x["id"] for x in out["aircraft"]]
        self.assertEqual(len(ids), 6)
        self.assertIn("w", ids)

    def test_emergency_squawk_refreshed(self):
        static = {"matrixPlaylist": {"b": {"at": 10 ** 13, "payload": matrix_payload("b", squawk="7700")}}}
        out, _ = self.build(matrix_payload("a"), [live("a", 1), live("b", 2, squawk="7600")], static)
        self.assertEqual(out["aircraft"][1]["squawk"], "7600")
        out, _ = self.build(matrix_payload("a"), [live("a", 1), live("b", 2)], static)
        self.assertNotIn("squawk", out["aircraft"][1])  # cleared

    def test_full_body_fits_the_firmware_limit(self):
        now_ms = 10 ** 13
        long = {"airline": "X" * 48, "originCity": "Y" * 64, "destCity": "Z" * 64, "make": "M" * 32}
        static = {"matrixPlaylist": {k: {"at": now_ms, "payload": matrix_payload(k, **long)} for k in "bcdef"}}
        pool = [live(k, i + 1) for i, k in enumerate("bcdefw")]
        out, _ = self.build(matrix_payload("w", **long), pool, static)
        self.assertEqual(len(out["aircraft"]), 6)
        self.assertLess(len(json.dumps(out, separators=(",", ":"))), 16384)  # firmware MAX_DISPLAY_BODY


@unittest.skipUnless(shutil.which("node"), "node not installed")
class NearestLivePool(unittest.TestCase):
    def test_live_pool_lists_rotation_pool(self):
        nodes = {CONFIG: [HOME], "Fetch Nearby States": [{"time": 1, "states": [
            opensky("aaa111", "SIA1", 1.01, 103.0, 1000), opensky("bbb222", "SIA2", 1.02, 103.0, 1000),
            opensky("ccc333", "SIA3", 1.12, 103.0, 1000)]}], "Fetch Nearby States (FR24)": [fr24_feed()]}
        out = run(code(T1, "Nearest Aircraft"), nodes)[0][0]
        self.assertEqual([c["key"] for c in out["livePool"]], ["aaa111", "bbb222"])  # ccc333 is ~13 km out

    def test_empty_sky_forgets_the_playlist(self):
        nodes = {CONFIG: [HOME], "Fetch Nearby States": [{"time": 1, "states": None}],
                 "Fetch Nearby States (FR24)": [fr24_feed()]}
        _, sd = run(code(T1, "Nearest Aircraft"), nodes, static={"matrixPlaylist": {"a": {}}})
        self.assertNotIn("matrixPlaylist", sd)
