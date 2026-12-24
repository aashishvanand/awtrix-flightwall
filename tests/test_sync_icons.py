"""sync_icons.py: n8n API safety, pagination, missing_tailfin pruning, backups."""
import http.server
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import sync_icons as si  # noqa: E402


def env_dir(text):
    d = tempfile.mkdtemp()
    with open(os.path.join(d, ".env"), "w") as f:
        f.write(text)
    return d


class LoadEnv(unittest.TestCase):
    def setUp(self):
        si.load_env.cache_clear()
        self.addCleanup(si.load_env.cache_clear)

    def load(self, text):
        with mock.patch.object(si, "HERE", env_dir(text)):
            return si.load_env()

    def test_refuses_plain_http_to_lan_host(self):
        with self.assertRaisesRegex(SystemExit, "plain HTTP"):
            self.load("n8n=k\nn8nurl=192.168.1.5:5678\n")

    def test_lan_http_with_opt_in(self):
        with mock.patch("sys.stderr"):
            self.assertEqual(self.load("n8n=k\nn8nurl=192.168.1.5:5678\nn8nAllowHttp=1\n"),
                             ("http://192.168.1.5:5678", "k"))

    def test_localhost_and_https_allowed(self):
        self.assertEqual(self.load("n8n=k\nn8nurl=localhost:5678\n")[0], "http://localhost:5678")
        si.load_env.cache_clear()
        self.assertEqual(self.load("n8n=k\nn8nurl=https://n8n.example/\n")[0], "https://n8n.example")

    def test_missing_keys(self):
        with self.assertRaisesRegex(SystemExit, "missing n8n"):
            self.load("n8nurl=localhost\n")

    def test_missing_file(self):
        with mock.patch.object(si, "HERE", tempfile.mkdtemp()), self.assertRaisesRegex(SystemExit, "No .env"):
            si.load_env()


class _Handler(http.server.BaseHTTPRequestHandler):
    hits = []

    def do_GET(self):
        _Handler.hits.append((self.path, self.headers.get("X-N8N-API-KEY")))
        if self.path.startswith("/api/v1/redirect"):
            self.send_response(302)
            self.send_header("Location", "http://evil.invalid/steal")
            self.end_headers()
        elif self.path.startswith("/api/v1/flaky") and len(_Handler.hits) < 2:
            self.send_response(503)
            self.end_headers()
        else:
            body = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *a):
        pass


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Handler.hits = []
        base = f"http://127.0.0.1:{self.server.server_port}"
        patcher = mock.patch.object(si, "load_env", return_value=(base, "secret-key"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_redirect_not_followed(self):
        with self.assertRaisesRegex(SystemExit, "refusing to follow"):
            si.api("GET", "/redirect")
        self.assertEqual(len(_Handler.hits), 1)

    def test_transient_failure_retried(self):
        with mock.patch.object(si.time, "sleep"):
            self.assertEqual(si.api("GET", "/flaky"), {"ok": True})
        self.assertEqual(len(_Handler.hits), 2)

    def test_unreachable_is_concise(self):
        with mock.patch.object(si, "load_env", return_value=("http://127.0.0.1:1", "k")), \
                mock.patch.object(si.time, "sleep"), self.assertRaisesRegex(SystemExit, "reachable"):
            si.api("GET", "/x")


class _KeepAliveHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    peers = set()

    def do_GET(self):
        _KeepAliveHandler.peers.add(self.client_address)
        body = json.dumps({"path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        if self.path.endswith("/drop"):
            # Close after answering without announcing it, like a server
            # timing out an idle keep-alive connection.
            self.close_connection = True

    def log_message(self, *a):
        pass


class KeepAlive(unittest.TestCase):
    def test_connection_reused_and_reconnects(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _KeepAliveHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        si._drop_connection()
        self.addCleanup(si._drop_connection)
        with mock.patch.object(si, "load_env", return_value=(base, "k")):
            for i in range(5):
                self.assertEqual(si.api("GET", f"/x{i}"), {"path": f"/api/v1/x{i}"})
            self.assertEqual(len(_KeepAliveHandler.peers), 1)  # one TCP connection for all five
            si.api("GET", "/drop")
            # The reused socket is now dead server-side; a call that is not
            # retried still succeeds through the one reconnect.
            self.assertEqual(si.api("GET", "/after", retry=False), {"path": "/api/v1/after"})


class Paginate(unittest.TestCase):
    def test_follows_cursor(self):
        pages = [{"data": [1, 2], "nextCursor": "c1"}, {"data": [3], "nextCursor": None}]
        with mock.patch.object(si, "api", side_effect=pages) as api:
            self.assertEqual(si.paginate("/data-tables"), [1, 2, 3])
        self.assertEqual(api.call_args_list[1].kwargs["query"]["cursor"], "c1")


class MissingCoverage(unittest.TestCase):
    icaos, iatas = {"gcr", "sia"}, {"sq"}

    def cov(self, **row):
        return si.missing_coverage(row, self.icaos, self.iatas)

    def test_iata_match_covers(self):
        self.assertEqual(self.cov(icao="sia", iataCode="sq", flightNumber="SIA12"), "covered")

    def test_prefix_guess_is_not_coverage(self):
        # The workflow logs GCR as a guess from the callsign; Lookup Icon never asks for it.
        self.assertEqual(self.cov(icao="gcr", iataCode="", flightNumber="GCR7964"), "guess")

    def test_explicit_guess_column(self):
        self.assertEqual(self.cov(icao="gcr", icaoGuess="gcr", flightNumber="X1"), "guess")
        self.assertEqual(self.cov(icao="gcr", icaoGuess="", flightNumber="GCR7964"), "covered")

    def test_reported_icao_differs_from_callsign(self):
        self.assertEqual(self.cov(icao="gcr", flightNumber="ABC123"), "covered")

    def test_uncovered(self):
        self.assertIsNone(self.cov(icao="zzz", iataCode="zz", flightNumber="ZZZ1"))

    def test_prune_only_deletes_covered(self):
        rows = [{"id": 1, "airline": "sq", "icao": None, "iataCode": "sq", "flightNumber": "SIA1"},
                {"id": 2, "airline": "gcr", "icao": "gcr", "iataCode": "", "flightNumber": "GCR7964"}]
        icon_rows = {"sq": {"icao": "sia", "iata": "sq"}, "gcr": {"icao": "gcr", "iata": ""}}
        with mock.patch.object(si, "list_tables", return_value=[{"name": si.MISSING_TABLE, "id": "t"}]), \
                mock.patch.object(si, "paginate", return_value=rows), \
                mock.patch.object(si, "api") as api, mock.patch("builtins.print"):
            si.prune_missing(icon_rows, dry_run=False)
        deleted = [json.loads(c.kwargs["query"]["filter"])["filters"][0]["value"] for c in api.call_args_list]
        self.assertEqual(deleted, [1])


class Backup(unittest.TestCase):
    def test_atomic_owner_only(self):
        path = os.path.join(tempfile.mkdtemp(), "b.json")
        si.write_backup([{"code": "00"}], path)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path) as f:
            self.assertEqual(json.load(f), [{"code": "00"}])
        self.assertEqual(os.listdir(os.path.dirname(path)), ["b.json"])


class IcaoCodes(unittest.TestCase):
    def test_icao_argument_format(self):
        self.assertEqual(si.parse_icao(["sq=SIA", "zz="]), {"sq": "sia", "zz": ""})
        for bad in ("sq=SI", "sq=SIAX", "sq=S1A", "sq=Singapore"):
            with self.subTest(bad), self.assertRaisesRegex(SystemExit, "three-letter"):
                si.parse_icao([bad])

    def test_codes_typed_with_capitals_are_lowercased(self):
        rows = {"sq": {"code": "sq", "icao": "SIA ", "iata": "SQ", "name": "Singapore Airlines"},
                "qr": {"code": "qr", "icao": "qtr", "iata": "qr", "name": "Qatar"}}
        self.assertEqual(si.lowercase_codes(rows), {"sq": {**rows["sq"], "icao": "sia", "iata": "sq"}})


class CodesValidation(unittest.TestCase):
    def test_codes_for_table_only_row_fails_cleanly(self):
        src = tempfile.mkdtemp()
        open(os.path.join(src, "00.webp"), "wb").close()
        argv = ["sync_icons.py", "--input", src, "--codes", "orphan", "--dry-run"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(si, "find_table", return_value="t"), \
                mock.patch.object(si, "read_rows", return_value={"orphan": dict.fromkeys(si.COLUMNS, "")}):
            with self.assertRaisesRegex(SystemExit, "--codes needs a source logo"):
                si.main()


if __name__ == "__main__":
    unittest.main()
