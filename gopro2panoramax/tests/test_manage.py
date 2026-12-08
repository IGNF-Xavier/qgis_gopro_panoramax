import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from gopro2panoramax import cli
from gopro2panoramax.history import UploadHistory
from gopro2panoramax.panoramax_api import ApiError, PanoramaxClient, Response, Transport


class FakeServer(Transport):
    """Serveur Panoramax en memoire : lots, sequences, liste, modification, suppression."""

    def __init__(self):
        self.sets, self.cols, self.files, self.n = {}, {}, {}, 0
        self.filters = []
        self.reject_or_filter = False

    def _json(self, code, obj=None):
        return Response(code, {}, b"" if obj is None else json.dumps(obj).encode())

    def request(self, method, url, headers, body, timeout):
        u = urlsplit(url)
        path, q = u.path, parse_qs(u.query, keep_blank_values=True)
        data = json.loads(body) if body and headers.get("Content-Type") == "application/json" else {}
        if headers.get("Authorization") != "Bearer TOK":
            return self._json(401, {"message": "unauthorized"})
        parts = path.strip("/").split("/")
        if path == "/api/users/me/upload_sets":
            f = q.get("filter", [None])[0]
            self.filters.append(f)
            if self.reject_or_filter and f and " OR " in f:
                return self._json(400, {"message": "bad filter"})
            # Comme le vrai serveur (verifie) : la liste ne renseigne ni `ready` ni `items_status`.
            return self._json(200, {"upload_sets": [dict(s, ready=False, items_status=None) for s in self.sets.values()]})
        if path == "/api/users/me/collection":
            if not self.cols:  # comportement reel : 404 quand l'utilisateur n'a aucune sequence
                return self._json(404, {"message": "No data loaded for user u1"})
            return self._json(200, {"links": [{"rel": "child", "href": "https://pano.test/api/collections/%s" % cid,
                                               "title": c["title"]} for cid, c in self.cols.items()]})
        if path == "/api/upload_sets" and method == "POST":
            self.n += 1
            us_id = "US%d" % self.n
            cid = "COL%d" % self.n
            self.sets[us_id] = {"id": us_id, "title": data["title"], "created_at": "2026-12-05T10:00:00Z", "completed": False,
                                "dispatched": False, "ready": False, "nb_items": 0, "visibility": data.get("visibility"),
                                "items_status": {"prepared": 0, "preparing": 0, "broken": 0, "not_processed": 0},
                                "associated_collections": [{"id": cid, "nb_items": 0, "links": [], "ready": False}]}
            self.cols[cid] = {"id": cid, "title": data["title"], "geovisio:visibility": data.get("visibility"),
                              "stats:items": {"count": 0}}
            self.files[us_id] = []
            return self._json(200, self.sets[us_id])
        if parts[:2] == ["api", "upload_sets"] and len(parts) >= 3:
            us = self.sets.get(parts[2])
            if us is None:
                return self._json(404, {"message": "not found"})
            if len(parts) == 4 and parts[3] == "files":
                if method == "POST":
                    name = body.split(b'filename="')[1].split(b'"')[0].decode()
                    self.files[parts[2]].append(name)
                    us["nb_items"] += 1
                    return self._json(202, {"file_name": name})
                return self._json(200, {"files": [{"file_name": n} for n in self.files[parts[2]]]})
            if len(parts) == 4 and parts[3] == "complete":
                us["completed"] = us["ready"] = True
                us["items_status"]["prepared"] = us["nb_items"]
                return self._json(200, us)
            if method == "PATCH":
                us.update(data)
                return self._json(200, us)
            if method == "DELETE":
                for c in us["associated_collections"]:
                    self.cols.pop(c["id"], None)
                del self.sets[parts[2]]
                return self._json(204)
            return self._json(200, us)
        if parts[:2] == ["api", "collections"] and len(parts) == 3:
            col = self.cols.get(parts[2])
            if col is None:
                return self._json(404, {"message": "not found"})
            if method == "PATCH":
                col["geovisio:visibility"] = data.get("visibility", col["geovisio:visibility"])
                return self._json(200, col)
            if method == "DELETE":
                del self.cols[parts[2]]
                return self._json(204)
            return self._json(200, col)
        return self._json(404, {"message": "route inconnue " + path})


def run(argv):
    out, err = io.StringIO(), None
    with contextlib.redirect_stdout(out):
        try:
            rc = cli.main(argv)
        except SystemExit as e:
            rc, err = 1, str(e)
    return rc, out.getvalue(), err


class ManageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_appdata = os.environ.get("APPDATA")
        os.environ["APPDATA"] = self.tmp.name  # journal et jetons de test isoles
        self.server = FakeServer()
        cli._transport = self.server
        self.api = ["--api-url", "https://pano.test", "--token", "TOK"]
        self.folder = os.path.join(self.tmp.name, "lot")
        os.makedirs(self.folder)
        for n in ("a.jpg", "b.jpg", "c.jpg"):
            with open(os.path.join(self.folder, n), "wb") as f:
                f.write(b"\xff\xd8x")

    def tearDown(self):
        cli._transport = None
        if self._old_appdata is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = self._old_appdata
        self.tmp.cleanup()

    def upload(self, *extra):
        return run(["upload", self.folder, *self.api, "--yes", *extra])

    def test_upload_is_recorded_and_listed(self):
        rc, out, err = self.upload("--title", "ma balade", "--visibility", "owner-only")
        self.assertEqual(rc, 0, err)
        entries = UploadHistory().all("https://pano.test")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["title"], "ma balade")
        self.assertEqual(entries[0]["status"], "envoye")
        rc, out, _ = run(["list", *self.api])
        self.assertEqual(rc, 0)
        self.assertIn("US1", out)
        self.assertIn("ma balade", out)
        self.assertIn("owner-only", out)
        self.assertIn("pret", out)

    def test_list_fallback_when_or_filter_rejected(self):
        self.upload()
        self.server.reject_or_filter = True
        rc, out, _ = run(["list", *self.api])
        self.assertEqual(rc, 0)
        self.assertIn("US1", out)
        self.assertEqual(self.server.filters[-1], "")  # repli sur le filtre vide

    def test_list_marks_missing_on_server(self):
        self.upload()
        del self.server.sets["US1"]  # supprime hors de l'outil
        rc, out, _ = run(["list", *self.api])
        self.assertIn("absent du serveur", out)

    def test_list_json(self):
        self.upload("--title", "t")
        rc, out, _ = run(["list", *self.api, "--json"])
        rows = json.loads(out)
        self.assertEqual(rows[0]["id"], "US1")
        self.assertEqual(rows[0]["sequences"], ["COL1"])
        self.assertEqual(rows[0]["dossier"], os.path.abspath(self.folder))

    def test_show_lists_actions(self):
        self.upload()
        rc, out, _ = run(["show", "US1", *self.api])
        self.assertEqual(rc, 0)
        self.assertIn("visibility US1", out)
        self.assertIn("delete US1", out)
        self.assertIn("delete-sequence COL1", out)

    def test_delete_requires_confirmation(self):
        self.upload()
        rc, out, err = run(["delete", "US1", *self.api])  # stdin non interactif, pas de --yes
        self.assertEqual(rc, 1)
        self.assertIn("--yes", err)
        self.assertIn("US1", self.server.sets)

    def test_delete_then_reupload_makes_new_set(self):
        self.upload()
        rc, out, err = run(["delete", "US1", *self.api, "--yes"])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("US1", self.server.sets)
        self.assertNotIn("COL1", self.server.cols)
        self.assertEqual(UploadHistory().all()[0]["status"], "supprime")
        self.assertFalse(os.path.exists(os.path.join(self.folder, cli.STATE_FILE)))
        rc, out, _ = run(["list", *self.api])
        self.assertNotIn("US1", out)
        rc, out, _ = run(["list", *self.api, "--history"])
        self.assertIn("supprime", out)
        rc, out, err = self.upload()
        self.assertEqual(rc, 0, err)
        self.assertIn("US2", self.server.sets)

    def test_resume_when_set_vanished(self):
        self.upload()
        # l'etat local pointe vers un lot qui n'existe plus (supprime depuis le site)
        del self.server.sets["US1"]
        rc, out, err = self.upload()
        self.assertEqual(rc, 0, err)
        self.assertIn("n'existe plus", out)
        self.assertIn("US2", self.server.sets)

    def test_visibility_updates_set_and_sequences(self):
        self.upload("--visibility", "owner-only")
        rc, out, err = run(["visibility", "US1", "anyone", *self.api])  # confirmation requise
        self.assertEqual(rc, 1)
        self.assertEqual(self.server.sets["US1"]["visibility"], "owner-only")
        rc, out, err = run(["visibility", "US1", "anyone", *self.api, "--yes"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.server.sets["US1"]["visibility"], "anyone")
        self.assertEqual(self.server.cols["COL1"]["geovisio:visibility"], "anyone")
        rc, out, err = run(["visibility", "US1", "owner-only", *self.api])  # restreindre : pas de confirmation
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.server.cols["COL1"]["geovisio:visibility"], "owner-only")

    def test_delete_sequence(self):
        self.upload()
        rc, out, err = run(["delete-sequence", "COL1", *self.api, "--yes"])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("COL1", self.server.cols)
        rc, out, err = run(["delete-sequence", "COL1", *self.api, "--yes"])
        self.assertEqual(rc, 1)
        self.assertIn("introuvable", err)

    def test_not_logged_in(self):
        rc, out, err = run(["list", "--api-url", "https://pano.test"])
        self.assertEqual(rc, 1)
        self.assertIn("login", err)

    def test_my_collections_empty_and_filled(self):
        c = PanoramaxClient("https://pano.test", token="TOK", transport=self.server)
        self.assertEqual(c.list_my_collections(), [])  # 404 -> liste vide, pas d'erreur
        c.create_upload_set("x")
        cols = c.list_my_collections()
        self.assertEqual([x["id"] for x in cols], ["COL1"])

    def test_client_methods(self):
        c = PanoramaxClient("https://pano.test", token="TOK", transport=self.server)
        us = c.create_upload_set("x")
        c.patch_upload_set(us["id"], visibility="logged-only")
        self.assertEqual(c.get_upload_set(us["id"])["visibility"], "logged-only")
        c.delete_upload_set(us["id"])
        with self.assertRaises(ApiError) as cm:
            c.get_upload_set(us["id"])
        self.assertEqual(cm.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
