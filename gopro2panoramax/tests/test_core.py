import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(__file__))
import synth  # noqa: E402

from gopro2panoramax import auth, track  # noqa: E402
from gopro2panoramax.gpmf import TelemetryError, read_telemetry  # noqa: E402
from gopro2panoramax.panoramax_api import (  # noqa: E402
    ApiError, PanoramaxClient, Response, Transport, build_multipart, normalize_url,
)

STEP_DEG = 0.5 / 111195.0  # 0.5 m vers le nord a 10 Hz = 5 m/s
START = datetime(2026, 12, 2, 9, 15, 0, tzinfo=timezone.utc)


def make_video(path, seconds=60, with_gps=True, jump_at=None):
    payloads = []
    for s in range(seconds):
        rows = []
        for k in range(10):
            n = s * 10 + k
            lat = 45.0 + n * STEP_DEG
            if jump_at is not None and n == jump_at:
                lat += 0.01  # saut aberrant (~1 km)
            days, secs = synth.days_secs(START + timedelta(seconds=n / 10.0))
            rows.append((lat, 5.0, 100.0, 5.0, days, secs, 1.2, 3))
        payloads.append(synth.gps9_payload(rows, with_gps=with_gps))
    synth.make_mp4(path, payloads)


class GpmfTests(unittest.TestCase):
    def test_reads_gps9(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "v.mp4")
            make_video(p)
            tel = read_telemetry(p)
        self.assertEqual(tel.device, "HERO11 Black")
        self.assertTrue(tel.has_gps_stream)
        self.assertEqual(len(tel.gps), 600)
        self.assertAlmostEqual(tel.duration, 60.0, places=2)
        a, b = tel.gps[0], tel.gps[-1]
        self.assertAlmostEqual(a.lat, 45.0, places=6)
        self.assertAlmostEqual(a.alt, 100.0, places=2)
        self.assertEqual(a.utc, START)
        self.assertEqual(a.fix, 3)
        self.assertAlmostEqual(a.dop, 1.2, places=2)
        self.assertAlmostEqual(track.haversine_m(a, b), 299.5, delta=1.0)

    def test_telemetry_without_gps(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "v.mp4")
            make_video(p, seconds=3, with_gps=False)
            tel = read_telemetry(p)
        self.assertFalse(tel.has_gps_stream)
        self.assertEqual(tel.gps, [])
        self.assertIn("ACCL", tel.streams)

    def test_gps5_and_gps9_are_not_double_counted(self):
        payloads = []
        for s in range(5):
            rows9, rows5 = [], []
            for k in range(10):
                n = s * 10 + k
                days, secs = synth.days_secs(START + timedelta(seconds=n / 10.0))
                rows9.append((45.0 + n * STEP_DEG, 5.0, 100.0, 5.0, days, secs, 1.2, 3))
            for k in range(18):
                rows5.append((45.0 + (s * 18 + k) * STEP_DEG, 5.0, 100.0, 5.0))
            payloads.append(synth.gps9_payload(rows9, extra=synth.gps5_stream(rows5)))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "v.mp4")
            synth.make_mp4(p, payloads)
            tel = read_telemetry(p)
        self.assertEqual(len(tel.gps), 50)  # GPS9 seul, pas 50 + 90
        self.assertIn("GPS5", tel.streams)

    def test_gps5_only(self):
        payloads = [synth.gps9_payload([], with_gps=False, extra=synth.gps5_stream(
            [(45.0 + k * STEP_DEG, 5.0, 100.0, 5.0) for k in range(18)])) for _ in range(3)]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "v.mp4")
            synth.make_mp4(p, payloads)
            tel = read_telemetry(p)
        self.assertEqual(len(tel.gps), 54)
        self.assertEqual(tel.gps[0].fix, 3)
        self.assertEqual(tel.gps[0].utc, datetime(2026, 12, 2, 9, 15, 0, tzinfo=timezone.utc))

    def test_no_gpmd_track(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "v.mp4")
            with open(p, "wb") as f:
                f.write(synth.box(b"ftyp", b"mp41\0\0\0\0mp41") + synth.box(b"moov", b""))
            with self.assertRaises(TelemetryError):
                read_telemetry(p)


class TrackTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        p = os.path.join(self.d.name, "v.mp4")
        make_video(p, jump_at=300)
        self.points = read_telemetry(p).gps

    def tearDown(self):
        self.d.cleanup()

    def test_filter_drops_spike(self):
        kept = track.filter_points(self.points)
        self.assertEqual(len(kept), 599)

    def test_sampling_every_5m(self):
        kept = track.filter_points(self.points)
        plans = track.select_frames(kept, every_m=5.0)
        self.assertTrue(59 <= len(plans) <= 61, len(plans))
        gaps = [track.haversine_m(a.point, b.point) for a, b in zip(plans, plans[1:])]
        self.assertTrue(all(4.4 <= g <= 5.6 for g in gaps), gaps[:8])
        self.assertAlmostEqual(sum(gaps) / len(gaps), 5.0, delta=0.1)
        self.assertAlmostEqual(plans[10].heading, 0.0, delta=1.0)

    def test_diagnose_no_fix(self):
        raw = [track.GpsPoint(t=i / 10, utc=START, lat=0.0, lon=0.0, dop=99.99, fix=0) for i in range(100)]
        raw[-1].lat, raw[-1].lon = 48.8, 2.4
        kept = track.filter_points(raw)
        self.assertEqual(kept, [])
        msg = track.diagnose_gps(raw, kept)
        self.assertIn("jamais obtenu de position valide", msg)
        self.assertIn("100 %", msg)
        self.assertIsNone(track.diagnose_gps(self.points, track.filter_points(self.points)))

    def test_stationary_makes_no_frames(self):
        still = [track.GpsPoint(t=i / 10, utc=START + timedelta(seconds=i / 10), lat=45.0, lon=5.0, speed=0.0, fix=3)
                 for i in range(100)]
        self.assertEqual(len(track.select_frames(still, every_m=5.0)), 0)

    def test_interpolate(self):
        pt = track.interpolate_at(self.points, 10.05)
        self.assertIsNotNone(pt)
        self.assertIsNone(track.interpolate_at(self.points, 999))

    def test_gpx_loading(self):
        gpx = """<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>
        <trkpt lat="45.0" lon="5.0"><ele>10</ele><time>2026-12-02T09:15:00Z</time></trkpt>
        <trkpt lat="45.0001" lon="5.0"><ele>11</ele><time>2026-12-02T09:15:02Z</time></trkpt>
        </trkseg></trk></gpx>"""
        path = os.path.join(self.d.name, "t.gpx")
        with open(path, "w") as f:
            f.write(gpx)
        pts = track.load_gpx(path, START)
        self.assertEqual([p.t for p in pts], [0.0, 2.0])
        self.assertEqual(pts[1].alt, 11.0)


def make_nofix_video(path, seconds=40, rtc_offset_s=0.0):
    """Video dont le GPS n'a jamais de fix, mais avec l'horloge (RTC) de la camera."""
    payloads = []
    for s in range(seconds):
        rows = []
        for k in range(10):
            n = s * 10 + k
            days, secs = synth.days_secs(START + timedelta(seconds=n / 10.0 + rtc_offset_s))
            rows.append((0.0, 0.0, -17.0, 0.0, days, secs, 99.99, 0))
        payloads.append(synth.gps9_payload(rows))
    synth.make_mp4(path, payloads)


def write_gpx(path, seconds=40, step_s=1.0, skip=(), start_lat=45.0, speed=5.0):
    pts = []
    n = int(seconds / step_s)
    for i in range(-3, n + 3):
        t = i * step_s
        if i in skip:
            continue
        lat = start_lat + t * speed / 111195.0
        ts = (START + timedelta(seconds=t)).strftime("%Y-%m-%dT%H:%M:%SZ")
        pts.append('<trkpt lat="%.7f" lon="5.0"><ele>100</ele><time>%s</time></trkpt>' % (lat, ts))
    with open(path, "w") as f:
        f.write('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
                + "".join(pts) + "</trkseg></trk></gpx>")


class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.video = os.path.join(self.d.name, "v.mp4")
        self.gpx = os.path.join(self.d.name, "t.gpx")

    def tearDown(self):
        self.d.cleanup()

    def _args(self, **kw):
        import argparse

        base = dict(offset_ms=0.0, max_dop=5.0, gpx=self.gpx, gps_source="auto", start=None)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_estimate_video_start_ignores_default_dates(self):
        make_nofix_video(self.video, rtc_offset_s=0.4)
        pts = read_telemetry(self.video).gps
        pts[0].utc = datetime(2021, 3, 7, tzinfo=timezone.utc)  # date par defaut ecrite au debut
        start = track.estimate_video_start(pts)
        self.assertAlmostEqual((start - START).total_seconds(), 0.4, delta=0.2)

    def test_auto_fallback_to_gpx_and_start_from_camera_clock(self):
        from gopro2panoramax import cli

        make_nofix_video(self.video)
        write_gpx(self.gpx)
        r = cli.resolve_track(self.video, self._args())
        self.assertEqual(r.source, "GPX")
        self.assertTrue(any("horloge de la camera" in n for n in r.notes))
        self.assertTrue(r.points[0].t >= 0 and r.points[-1].t <= 40.01)
        self.assertGreater(len(r.points), len(r.raw))  # interpolation
        plans = track.select_frames(r.points, every_m=5.0)
        self.assertTrue(39 <= len(plans) <= 41, len(plans))  # 40 s x 5 m/s = 200 m, une image tous les 5 m

    def test_auto_keeps_camera_when_good(self):
        from gopro2panoramax import cli

        make_video(self.video, seconds=30)
        write_gpx(self.gpx, seconds=30, start_lat=46.0)
        r = cli.resolve_track(self.video, self._args())
        self.assertEqual(r.source, "camera")
        self.assertAlmostEqual(r.points[0].lat, 45.0, places=3)

    def test_force_gpx_and_explicit_start(self):
        from gopro2panoramax import cli

        make_video(self.video, seconds=30)
        write_gpx(self.gpx, seconds=30, start_lat=46.0)
        r = cli.resolve_track(self.video, self._args(gps_source="gpx", start="2026-12-02T09:15:00Z"))
        self.assertEqual(r.source, "GPX")
        self.assertAlmostEqual(r.points[0].lat, 46.0, places=3)

    def test_no_gpx_and_no_fix_gives_clear_error(self):
        from gopro2panoramax import cli

        make_nofix_video(self.video)
        with self.assertRaises(cli.TrackError) as cm:
            cli.resolve_track(self.video, self._args(gpx=None))
        self.assertIn("--gpx", str(cm.exception))
        self.assertIn("jamais obtenu de position valide", str(cm.exception))

    def test_gpx_not_covering_video(self):
        from gopro2panoramax import cli

        make_nofix_video(self.video)
        write_gpx(self.gpx)
        with self.assertRaises(cli.TrackError):
            cli.resolve_track(self.video, self._args(offset_ms=3600 * 1000.0))

    def test_densify_does_not_bridge_large_gaps(self):
        pts = [track.GpsPoint(t=t, utc=START + timedelta(seconds=t), lat=45 + t * 4.5e-5, lon=5.0, fix=3)
               for t in (0, 1, 2, 40, 41)]
        out = track.densify(pts, max_step_s=0.5, max_gap_s=5.0)
        self.assertEqual(len([p for p in out if 2 < p.t < 40]), 0)  # trou de 38 s non comble
        self.assertEqual(len([p for p in out if 0 < p.t < 1]), 1)  # 1 s -> 1 point intermediaire

    def test_gpx_with_gap_still_samples_both_sides(self):
        from gopro2panoramax import cli

        make_nofix_video(self.video)
        write_gpx(self.gpx, skip=range(15, 25))  # 10 s sans point
        r = cli.resolve_track(self.video, self._args())
        self.assertTrue(any("trou" in n and "non comble" in n for n in r.notes))
        plans = track.select_frames(r.points, every_m=5.0)
        self.assertGreater(len(plans), 20)


class ExifTests(unittest.TestCase):
    def test_roundtrip(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow absent")
        from gopro2panoramax.exif import build_exif

        pt = track.GpsPoint(t=1.0, utc=START + timedelta(milliseconds=250), lat=-45.5, lon=5.25, alt=123.4, speed=5.0)
        exif = build_exif(pt, heading=270.0, model="HERO11 Black")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.jpg")
            Image.new("RGB", (64, 32), "red").save(p, "JPEG", exif=exif.tobytes())
            with Image.open(p) as im:
                ex = im.getexif()
                gps = ex.get_ifd(0x8825)
                ifd = ex.get_ifd(0x8769)
        self.assertEqual(ex[0x0110], "HERO11 Black")
        self.assertEqual(gps[1], "S")
        self.assertAlmostEqual(float(gps[2][0]) + float(gps[2][1]) / 60 + float(gps[2][2]) / 3600, 45.5, places=5)
        self.assertEqual(gps[3], "E")
        self.assertAlmostEqual(float(gps[17]), 270.0, places=2)
        self.assertAlmostEqual(float(gps[6]), 123.4, places=2)
        self.assertEqual(gps[29], "2026:12:02")
        self.assertEqual(ifd[0x9003], "2026:12:02 09:15:00")
        self.assertEqual(ifd[0x9291], "250")


class FakeTransport(Transport):
    """Simule les routes de l'API Panoramax."""

    def __init__(self):
        self.calls = []
        self.claimed_after = 2  # le jeton devient valide au 3e test
        self.me_calls = 0
        self.files = {}
        self.dup = set()

    def request(self, method, url, headers, body, timeout):
        path = url.split("//", 1)[1].split("/", 1)[1]
        path = "/" + path
        self.calls.append((method, path, headers, body))
        if path.startswith("/api/auth/tokens/generate"):
            return Response(200, {}, json.dumps({"id": "tok1", "jwt_token": "JWT123",
                                                 "links": [{"rel": "claim", "href": "https://x/claim/tok1"}]}).encode())
        if path == "/api/users/me":
            self.me_calls += 1
            if headers.get("Authorization") != "Bearer JWT123" or self.me_calls <= self.claimed_after:
                return Response(401, {}, b'{"message":"unauthorized"}')
            return Response(200, {}, b'{"name":"alice","id":"u1"}')
        if path == "/api/upload_sets" and method == "POST":
            return Response(200, {}, b'{"id":"US1","ready":false}')
        if path == "/api/upload_sets/US1/files" and method == "POST":
            name = body.split(b'filename="')[1].split(b'"')[0].decode()
            if name in self.dup:
                return Response(409, {}, b'{"message":"duplicate"}')
            self.files[name] = len(body)
            return Response(202, {}, b'{"file_name":"%s"}' % name.encode())
        if path == "/api/upload_sets/US1/files" and method == "GET":
            return Response(200, {}, json.dumps({"files": [{"file_name": n} for n in self.files]}).encode())
        if path == "/api/upload_sets/US1/complete":
            return Response(200, {}, b'{"id":"US1"}')
        if path == "/api/upload_sets/US1":
            return Response(200, {}, b'{"id":"US1","ready":true,"nb_items":2}')
        return Response(404, {}, b'{"message":"nope"}')


class ApiTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_url("ign"), "https://panoramax.ign.fr")
        self.assertEqual(normalize_url("example.org/"), "https://example.org")

    def test_multipart(self):
        body, ctype = build_multipart({"isBlurred": "false"}, "file", "a.jpg", b"\xff\xd8DATA", "image/jpeg")
        boundary = ctype.split("boundary=")[1].encode()
        self.assertIn(b'name="isBlurred"', body)
        self.assertIn(b'filename="a.jpg"', body)
        self.assertIn(b"\xff\xd8DATA", body)
        self.assertTrue(body.endswith(b"--" + boundary + b"--\r\n"))

    def test_login_flow(self):
        tr = FakeTransport()
        client = PanoramaxClient("ign", transport=tr)
        with tempfile.TemporaryDirectory() as d:
            store = auth.FileTokenStore(os.path.join(d, "c.json"))
            opened = []
            user = auth.login(client, store, opened.append, poll=0, sleep=lambda s: None)
            self.assertEqual(user["name"], "alice")
            self.assertEqual(opened, ["https://x/claim/tok1"])
            self.assertEqual(store.load("https://panoramax.ign.fr"), "JWT123")
            store.delete("ign")
            self.assertIsNone(store.load("ign"))

    def test_login_timeout(self):
        tr = FakeTransport()
        tr.claimed_after = 10 ** 9
        client = PanoramaxClient("ign", transport=tr)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(auth.AuthError):
                auth.login(client, auth.FileTokenStore(os.path.join(d, "c.json")), lambda u: None,
                           timeout=0.05, poll=0, sleep=lambda s: None)

    def test_upload_flow(self):
        tr = FakeTransport()
        tr.dup.add("b.jpg")
        client = PanoramaxClient("ign", token="JWT123", transport=tr)
        us = client.create_upload_set("test", estimated_nb_files=2, semantics=[{"key": "k", "value": "v"}])
        self.assertEqual(us["id"], "US1")
        sent = json.loads(tr.calls[0][3])
        self.assertEqual(sent["semantics"], [{"key": "k", "value": "v", "action": "add"}])
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.jpg"), os.path.join(d, "b.jpg")
            for p in (a, b):
                with open(p, "wb") as f:
                    f.write(b"\xff\xd8x")
            self.assertIsNotNone(client.add_file("US1", a))
            self.assertIsNone(client.add_file("US1", b))  # 409 -> deja connu
        self.assertEqual([f["file_name"] for f in client.list_files("US1")], ["a.jpg"])
        client.complete_upload_set("US1")
        self.assertTrue(client.wait_ready("US1", poll=0)["ready"])
        self.assertTrue(all(c[2].get("Authorization") == "Bearer JWT123" for c in tr.calls))

    def test_error_is_raised(self):
        client = PanoramaxClient("ign", token="x", transport=FakeTransport())
        with self.assertRaises(ApiError) as cm:
            client.get_upload_set("unknown")
        self.assertEqual(cm.exception.status, 404)

    def test_real_http_transport(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"name": "bob", "auth": self.headers.get("Authorization")}).encode()
                self.send_response(200 if self.path == "/api/users/me" else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            client = PanoramaxClient("http://127.0.0.1:%d" % srv.server_port, token="T")
            me = client.me()
            self.assertEqual(me["auth"], "Bearer T")
            with self.assertRaises(ApiError):
                client.get_upload_set("zzz")
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
