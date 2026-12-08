"""Test de fumee dans un vrai QGIS (sans interface graphique) : transport, jeton, taches, fenetre.

Lancer avec le Python de QGIS :
    "C:\\Program Files\\QGIS 3.44.8\\bin\\python-qgis-ltr.bat" qgis_smoke.py
Un faux serveur Panoramax local (celui des tests du coeur) repond ; aucun appel reseau externe.
"""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "gopro2panoramax", "tests"))
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "gopro2panoramax", "src"))

tmp = tempfile.mkdtemp(prefix="pano_smoke_")
os.environ["QGIS_CUSTOM_CONFIG_PATH"] = os.path.join(tmp, "profile")
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from qgis.core import QgsApplication, QgsProject  # noqa: E402
from qgis.PyQt.QtCore import QEventLoop, QTimer  # noqa: E402

app = QgsApplication([], False)
app.initQgis()
am = QgsApplication.authManager()
assert am.setMasterPassword("test-only", True) or True

sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
import processing  # noqa: E402
from processing.core.Processing import Processing  # noqa: E402
from qgis.core import QgsProcessingFeedback  # noqa: E402

from panoramax_gopro.provider import PanoramaxProvider  # noqa: E402
from panoramax_gopro import external  # noqa: E402

Processing.initialize()
provider = PanoramaxProvider()
QgsApplication.processingRegistry().addProvider(provider)
from test_manage import FakeServer  # noqa: E402

fake = FakeServer()


class H(BaseHTTPRequestHandler):
    def _go(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else None
        from gopro2panoramax.panoramax_api import Response  # noqa: F401

        r = fake.request(self.command, "http://127.0.0.1:%d%s" % (self.server.server_port, self.path),
                         {k: v for k, v in self.headers.items()}, body, 5)
        self.send_response(r.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(r.body)))
        self.end_headers()
        self.wfile.write(r.body)

    do_GET = do_POST = do_PATCH = do_DELETE = _go

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % srv.server_port

from panoramax_gopro.core import service  # noqa: E402
from panoramax_gopro.core.history import UploadHistory  # noqa: E402
from panoramax_gopro.core.panoramax_api import ApiError, PanoramaxClient  # noqa: E402
from panoramax_gopro.qgis_io import QgisTokenStore, QgisTransport  # noqa: E402
from panoramax_gopro.tasks import FuncTask, start  # noqa: E402

results = []


def wait(cond, seconds):
    import time

    t0 = time.time()
    while not cond() and time.time() - t0 < seconds:
        QgsApplication.processEvents()
        time.sleep(0.02)


def check(name, cond, extra=""):
    results.append(cond)
    print(("OK   " if cond else "FAIL ") + name + (" " + str(extra) if extra and not cond else ""))


# 1) jeton dans le QgsAuthManager
store = QgisTokenStore()
store.save(BASE, "TOK", user="test")
check("jeton relu depuis QgsAuthManager", store.load(BASE) == "TOK", store.load(BASE))
store.save(BASE, "TOK2")
check("jeton mis a jour", store.load(BASE) == "TOK2")
store.save(BASE, "TOK")

# 2) transport : verbes GET/POST/PATCH/DELETE + erreurs HTTP
client = PanoramaxClient(BASE, token=store.load(BASE), transport=QgisTransport())
us = client.create_upload_set("smoke", estimated_nb_files=1, visibility="owner-only")
check("POST via QgsNetworkAccessManager", us["id"] == "US1", us)
client.patch_upload_set(us["id"], visibility="logged-only")
check("PATCH", client.get_upload_set(us["id"])["visibility"] == "logged-only")
try:
    PanoramaxClient(BASE, token="mauvais", transport=QgisTransport()).me()
    check("401 leve ApiError", False)
except ApiError as e:
    check("401 leve ApiError", e.status == 401)
client.delete_upload_set(us["id"])
try:
    client.get_upload_set(us["id"])
    check("DELETE puis 404", False)
except ApiError as e:
    check("DELETE puis 404", e.status == 404)

# 3) envoi complet dans une QgsTask
folder = os.path.join(tmp, "lot")
os.makedirs(folder)
for n in ("a.jpg", "b.jpg", "c.jpg"):
    with open(os.path.join(folder, n), "wb") as f:
        f.write(b"\xff\xd8x")
hist = UploadHistory(os.path.join(tmp, "uploads.json"))
out = {}
loop = QEventLoop()


def work(task):
    return service.upload_folder(client, folder, service.jpeg_files(folder), "lot", history=hist, log=task.log,
                                 progress=task.report)


def done(result, error):
    out["r"], out["e"] = result, error
    loop.quit()


logs = []
t = FuncTask("smoke", work, done, on_message=logs.append)
start(t)
QTimer.singleShot(20000, loop.quit)
loop.exec() if hasattr(loop, "exec") else loop.exec_()
check("envoi dans une QgsTask", out.get("e") is None and out.get("r") == "US2", out)
check("fichiers recus par le serveur", fake.files.get("US2") == ["a.jpg", "b.jpg", "c.jpg"], fake.files)
rows = service.list_rows(client, hist)
check("liste des envois", [r["id"] for r in rows] == ["US2"] and rows[0]["etat"] == "pret", rows)

# 4) fenetre complete, creee et detruite sans erreur
from panoramax_gopro.dialog import PanoramaxDialog  # noqa: E402

dlg = PanoramaxDialog(None)
dlg.instance.setCurrentText(BASE)
check("fenetre : connecte", "Connecte" in dlg.who.text(), dlg.who.text())
dlg.refresh_uploads()
wait(lambda: dlg.table.rowCount() == 1, 20)
check("fenetre : tableau rempli", dlg.table.rowCount() == 1 and dlg.table.item(0, 5).text() == "US2", dlg.table.rowCount())

# 5) couches
from panoramax_gopro import layers  # noqa: E402

gj = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"file": "a.jpg", "heading": 90.0},
      "geometry": {"type": "Point", "coordinates": [2.0, 48.0, 0]}}]}
with open(os.path.join(folder, "images.geojson"), "w") as f:
    json.dump(gj, f)
check("couches chargees", layers.load_folder(folder) == ["images"] and len(QgsProject.instance().mapLayers()) == 1)

# 6) nettete QImage ~ Pillow (memes seuils)
from panoramax_gopro import qt_sharpness  # noqa: E402
from panoramax_gopro.core.sharpness import sharpness_of_file  # noqa: E402

NIGHT = os.environ.get("PANO_TEST_IMAGES", "")  # dossier de JPEG reels (facultatif)
if os.path.isdir(NIGHT):
    names = sorted(n for n in os.listdir(NIGHT) if n.endswith(".jpg"))[::40][:10]
    pairs = [(sharpness_of_file(NIGHT + "/" + n), qt_sharpness.qt_sharpness_of_file(NIGHT + "/" + n)) for n in names]
    worst = max(abs(a - b) / a for a, b in pairs)
    print("   ecart relatif max Pillow/QImage : %.1f %%" % (100 * worst))
    check("nettete QImage proche de Pillow (<15 %)", worst < 0.15, pairs)

# 7) positionnement d'images par GPX (Pillow de QGIS)
from datetime import datetime, timedelta, timezone  # noqa: E402

from PIL import Image  # noqa: E402

from panoramax_gopro.core.geotag import geotag_folder, load_track  # noqa: E402

src = os.path.join(tmp, "photos")
os.makedirs(src)
start = datetime(2026, 12, 3, 8, 0, 0, tzinfo=timezone.utc)
gpx = os.path.join(tmp, "t.gpx")
with open(gpx, "w") as f:
    f.write('<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>' + "".join(
        '<trkpt lat="48.0" lon="%.6f"><time>%s</time></trkpt>' % (2 + i * 0.00005, (start + timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        for i in range(60)) + "</trkseg></trk></gpx>")
for i, s in enumerate((10, 20)):
    im = Image.new("RGB", (32, 32), (200, 100, 50))
    ex = Image.Exif()
    ex.get_ifd(0x8769)[0x9003] = (datetime(2026, 12, 3, 9, 0, 0) + timedelta(seconds=s)).strftime("%Y:%m:%d %H:%M:%S")
    im.save(os.path.join(src, "p%d.jpg" % i), exif=ex.tobytes())
res = geotag_folder(src, src + "_geotagues", load_track(gpx), tz_hours=1.0)
check("positionnement par GPX dans QGIS", len(res.tagged) == 2 and not res.outside_track, res)

# 8) fournisseur Processing : les algorithmes tournent comme dans la boite a outils / le modeleur / qgis_process
ids = sorted(a.id() for a in provider.algorithms())
check("10 algorithmes enregistres", len(ids) == 10, ids)


def run(alg, params, feedback=None):
    return processing.run("panoramax_gopro:" + alg, params, feedback=feedback)


api = {"INSTANCE": BASE, "TOKEN": "TOK"}
folder2 = os.path.join(tmp, "lot2")
os.makedirs(folder2)
for n in ("x.jpg", "y.jpg"):
    with open(os.path.join(folder2, n), "wb") as f:
        f.write(b"\xff\xd8x")
r = run("upload", dict(api, FOLDER=folder2, TITLE="via processing", VISIBILITY=1))
check("processing : envoi", r["UPLOAD_SET"] in fake.sets and fake.sets[r["UPLOAD_SET"]]["visibility"] == "owner-only", r)
us2 = r["UPLOAD_SET"]
r = run("list_uploads", dict(api, OUTPUT="TEMPORARY_OUTPUT"))
lay = r["OUTPUT"]
n_rows = lay.featureCount() if hasattr(lay, "featureCount") else QgsProject.instance().mapLayer(lay).featureCount()
check("processing : liste des envois (table)", n_rows >= 2, n_rows)
run("set_visibility", dict(api, UPLOAD_SET=us2, VISIBILITY=1))  # logged-only
check("processing : visibilite", fake.sets[us2]["visibility"] == "logged-only")
try:
    run("set_visibility", dict(api, UPLOAD_SET=us2, VISIBILITY=2))  # anyone sans confirmation
    check("processing : public refuse sans confirmation", False)
except Exception:
    check("processing : public refuse sans confirmation", fake.sets[us2]["visibility"] == "logged-only")
try:
    run("delete_upload", dict(api, UPLOAD_SET=us2))
    check("processing : suppression refusee sans confirmation", False)
except Exception:
    check("processing : suppression refusee sans confirmation", us2 in fake.sets)
run("delete_upload", dict(api, UPLOAD_SET=us2, CONFIRM=True))
check("processing : suppression confirmee", us2 not in fake.sets)
r = run("filter_blur", {"FOLDER": src, "MIN_SCORE": 0, "RATIO": 0.5, "DRY_RUN": True})
check("processing : nettete (simulation)", r["TOTAL"] == 2 and r["REJECTED"] == 0, r)
r = run("geotag", {"FOLDER": src, "GPX": gpx, "TZ": 1.0, "CLOCK_OFFSET": 0.0, "OVERWRITE": False,
                   "OUTPUT_FOLDER": os.path.join(tmp, "geo_out"), "IMAGES": "TEMPORARY_OUTPUT"})
check("processing : positionnement GPX", r["TAGGED"] == 2 and "IMAGES" in r, r)

VID = os.environ.get("PANO_TEST_VIDEO", "")  # video GoPro reelle (facultatif)
GPX = os.environ.get("PANO_TEST_GPX", "")  # trace GPX couvrant la video (facultatif)
if os.path.exists(VID) and os.path.exists(GPX):
    r = run("inspect_video", {"VIDEO": VID, "GPX": GPX, "OFFSET_MS": 0, "TRACK": "TEMPORARY_OUTPUT"})
    check("processing : verification du GPS", r["DISTANCE_M"] > 1000 and "TRACK" in r, r)
    diag = external.diagnose("")
    check("outil externe pret", diag["ready"], diag)
    if diag["ready"]:
        out = os.path.join(tmp, "extract_out")
        r = run("extract_video", {"VIDEOS": [VID], "GPX": GPX, "EVERY": 50.0, "OFFSET_MS": 0, "BLUR_FILTER": True,
                                  "PYTHON": "", "OUTPUT_FOLDER": out, "IMAGES": "TEMPORARY_OUTPUT"})
        check("processing : extraction video", r["COUNT"] > 20 and os.path.exists(os.path.join(out, "images.geojson")), r)
        import threading

        fb = QgsProcessingFeedback()
        threading.Timer(4.0, fb.cancel).start()
        try:
            run("extract_video", {"VIDEOS": [VID], "GPX": GPX, "EVERY": 5.0, "OFFSET_MS": 0, "BLUR_FILTER": True,
                                  "PYTHON": "", "OUTPUT_FOLDER": os.path.join(tmp, "x2")}, feedback=fb)
            check("processing : annulation de l'extraction", False)
        except Exception as e:
            check("processing : annulation de l'extraction", "annul" in str(e).lower(), e)

# 9) l'assistant lance les memes algorithmes (resultats charges dans le projet)
dlg.folder.setFilePath(src)
dlg.tag_gpx.setFilePath(gpx)
dlg.tag_tz.setValue(1.0)
dlg.do_geotag()
wait(lambda: dlg._busy is None and dlg.folder.filePath().endswith("_geotagues"), 30)
check("assistant : positionnement GPX", dlg.folder.filePath().endswith("_geotagues")
      and bool(QgsProject.instance().mapLayersByName("Images positionnees (photos_geotagues)")), dlg.folder.filePath())
if os.path.exists(VID) and os.path.exists(GPX):
    dlg.tool = external.diagnose("")
    dlg.video.setFilePath(VID)
    dlg.gpx.setFilePath(GPX)
    dlg.every.setValue(50)
    dlg.out_dir.setFilePath(os.path.join(tmp, "dlg_extract"))
    dlg.do_extract()
    wait(lambda: dlg._busy is None, 240)
    lyrs = QgsProject.instance().mapLayersByName("Images (dlg_extract)")
    check("assistant : extraction video + couche chargee", bool(lyrs) and lyrs[0].featureCount() > 20
          and dlg.folder.filePath().endswith("dlg_extract"), dlg.folder.filePath())

print("\n%d/%d OK" % (sum(results), len(results)))
srv.shutdown()
app.exitQgis()
sys.exit(0 if all(results) else 1)
