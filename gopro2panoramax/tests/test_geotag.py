import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from gopro2panoramax import cli
from gopro2panoramax.geotag import geotag_folder, image_utc, load_track, read_image_info, ImageInfo

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

GPX = """<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>
%s</trkseg></trk></gpx>"""


def write_gpx(path, start_utc, n=120, step=1.0):
    pts = []
    for i in range(n):
        t = start_utc + timedelta(seconds=i * step)
        pts.append('<trkpt lat="%.6f" lon="%.6f"><ele>100</ele><time>%s</time></trkpt>'
                   % (48.0, 2.0 + i * 0.00005, t.strftime("%Y-%m-%dT%H:%M:%SZ")))  # vers l'est, ~3.7 m/s
    with open(path, "w") as f:
        f.write(GPX % "\n".join(pts))


def make_jpeg(path, taken, color=(120, 130, 140), offset=None, with_gps=False):
    im = Image.new("RGB", (64, 48), color)
    ex = Image.Exif()
    ex.get_ifd(0x8769)[0x9003] = taken.strftime("%Y:%m:%d %H:%M:%S")
    if offset:
        ex.get_ifd(0x8769)[0x9011] = offset
    if with_gps:
        g = ex.get_ifd(0x8825)
        g[1], g[2], g[3], g[4] = "N", (1.0, 0.0, 0.0), "E", (1.0, 0.0, 0.0)
    im.save(path, "JPEG", quality=95, exif=ex.tobytes())


@unittest.skipIf(Image is None, "Pillow absent")
class GeotagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "photos")
        os.makedirs(self.src)
        self.start = datetime(2026, 12, 3, 8, 0, 0, tzinfo=timezone.utc)  # 08:00 UTC = 09:00 locale (UTC+1)
        self.gpx = os.path.join(self.tmp.name, "t.gpx")
        write_gpx(self.gpx, self.start)

    def tearDown(self):
        self.tmp.cleanup()

    def local(self, sec):  # heure EXIF locale (UTC+1) a `sec` secondes apres le debut de la trace
        return datetime(2026, 12, 3, 9, 0, 0) + timedelta(seconds=sec)

    def test_geotag_with_timezone_and_clock_offset(self):
        for i, s in enumerate((10, 20, 30)):
            make_jpeg(os.path.join(self.src, "p%d.jpg" % i), self.local(s + 5))  # horloge en avance de 5 s
        dst = os.path.join(self.tmp.name, "out")
        res = geotag_folder(self.src, dst, load_track(self.gpx), tz_hours=1.0, clock_offset_s=5.0)
        self.assertEqual((res.total, len(res.tagged), len(res.outside_track)), (3, 3, 0))
        info = read_image_info(os.path.join(dst, "p0.jpg"))
        self.assertTrue(info.has_gps)
        with Image.open(os.path.join(dst, "p1.jpg")) as im:
            gps = im.getexif().get_ifd(0x8825)
            lon = float(gps[4][0]) + float(gps[4][1]) / 60 + float(gps[4][2]) / 3600
            self.assertAlmostEqual(lon, 2.0 + 20 * 0.00005, places=4)  # t=20 s
            self.assertAlmostEqual(float(gps[17]), 90.0, delta=1.0)  # cap vers l'est
            self.assertEqual(im.getexif().get_ifd(0x8769)[0x9003], self.local(25).strftime("%Y:%m:%d %H:%M:%S"))

    def test_originals_untouched_and_pixels_not_recompressed(self):
        p = os.path.join(self.src, "a.jpg")
        make_jpeg(p, self.local(10))
        before = open(p, "rb").read()
        dst = os.path.join(self.tmp.name, "out")
        geotag_folder(self.src, dst, load_track(self.gpx), tz_hours=1.0)
        self.assertEqual(open(p, "rb").read(), before)
        a, b = before, open(os.path.join(dst, "a.jpg"), "rb").read()
        self.assertEqual(a[a.index(b"\xff\xda"):], b[b.index(b"\xff\xda"):])  # donnees image identiques

    def test_outside_track_no_time_and_existing_gps(self):
        make_jpeg(os.path.join(self.src, "late.jpg"), self.local(5000))
        make_jpeg(os.path.join(self.src, "has.jpg"), self.local(10), with_gps=True)
        Image.new("RGB", (8, 8)).save(os.path.join(self.src, "notime.jpg"))
        dst = os.path.join(self.tmp.name, "out")
        res = geotag_folder(self.src, dst, load_track(self.gpx), tz_hours=1.0)
        self.assertEqual(res.outside_track, ["late.jpg"])
        self.assertEqual(res.already_gps, ["has.jpg"])
        self.assertEqual(res.no_time, ["notime.jpg"])
        self.assertTrue(os.path.exists(os.path.join(dst, "has.jpg")))
        self.assertFalse(os.path.exists(os.path.join(dst, "late.jpg")))

    def test_timezone_priority(self):
        info = ImageInfo("x", taken=datetime(2026, 12, 3, 9, 0, 0), offset_min=120)
        self.assertEqual(image_utc(info, None, 0), datetime(2026, 12, 3, 7, 0, tzinfo=timezone.utc))
        self.assertEqual(image_utc(info, 1.0, 0), datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc))
        self.assertEqual(image_utc(info, 1.0, 10), datetime(2026, 12, 3, 7, 59, 50, tzinfo=timezone.utc))

    def test_gap_in_track_is_not_bridged(self):
        pts = load_track(self.gpx)
        pts = [p for p in pts if not 40 <= p.t - pts[0].t <= 80]  # trou de ~41 s
        make_jpeg(os.path.join(self.src, "gap.jpg"), self.local(60))
        res = geotag_folder(self.src, os.path.join(self.tmp.name, "out"), pts, tz_hours=1.0, max_gap_s=30)
        self.assertEqual(res.outside_track, ["gap.jpg"])

    def test_same_folder_refused(self):
        with self.assertRaises(ValueError):
            geotag_folder(self.src, self.src, load_track(self.gpx))

    def test_cli(self):
        make_jpeg(os.path.join(self.src, "a.jpg"), self.local(10))
        out = os.path.join(self.tmp.name, "res")
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = cli.main(["geotag", self.src, "--gpx", self.gpx, "-o", out, "--tz", "1"])
        self.assertEqual(rc, 0, buf.getvalue())
        with open(os.path.join(out, "images.geojson")) as f:
            self.assertEqual(len(json.load(f)["features"]), 1)


if __name__ == "__main__":
    unittest.main()
