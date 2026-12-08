"""Client de l'API Panoramax (bibliotheque standard uniquement).

Le transport HTTP est injectable : le plugin QGIS fournit le sien
(QgsBlockingNetworkRequest, qui respecte proxy et certificats de QGIS).
Routes verifiees dans la specification OpenAPI v2.17 de panoramax.ign.fr.
"""
from __future__ import annotations

import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import __version__

USER_AGENT = "gopro2panoramax/%s" % __version__

# Instances connues et licence appliquee aux images publiees (a verifier sur le site de l'instance).
KNOWN_INSTANCES = {
    "ign": {"url": "https://panoramax.ign.fr", "licence": "Licence Ouverte Etalab 2.0"},
    "osm-fr": {"url": "https://panoramax.openstreetmap.fr", "licence": "CC-BY-SA 4.0"},
}


def normalize_url(url: str) -> str:
    url = KNOWN_INSTANCES.get(url, {}).get("url", url).strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url.rstrip("/")


def licence_for(url: str) -> Optional[str]:
    url = normalize_url(url)
    for info in KNOWN_INSTANCES.values():
        if info["url"] == url:
            return info["licence"]
    return None


class ApiError(Exception):
    def __init__(self, status: int, message: str, payload=None):
        super().__init__("HTTP %s : %s" % (status, message))
        self.status = status
        self.message = message
        self.payload = payload


@dataclass
class Response:
    status: int
    headers: Dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def json(self):
        return json.loads(self.body.decode("utf-8")) if self.body else None


class Transport:
    """Interface : `request(method, url, headers, body, timeout) -> Response`."""

    def request(self, method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float) -> Response:
        raise NotImplementedError


class UrllibTransport(Transport):
    def request(self, method, url, headers, body, timeout):
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return Response(r.status, {k.lower(): v for k, v in r.headers.items()}, r.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, {k.lower(): v for k, v in e.headers.items()}, e.read())


def build_multipart(fields: Dict[str, str], file_field: str, filename: str, content: bytes, content_type: str):
    """Corps multipart/form-data. Retourne (corps, valeur de l'en-tete Content-Type)."""
    boundary = "----gopro2panoramax" + uuid.uuid4().hex
    parts: List[bytes] = []
    for name, value in fields.items():
        parts.append(
            ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (boundary, name, value)).encode("utf-8")
        )
    safe = filename.replace('"', "")
    parts.append(
        ('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\nContent-Type: %s\r\n\r\n'
         % (boundary, file_field, safe, content_type)).encode("utf-8")
    )
    parts.append(content)
    parts.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


class PanoramaxClient:
    def __init__(self, base_url: str, token: Optional[str] = None, transport: Optional[Transport] = None,
                 timeout: float = 60.0, sleep: Callable[[float], None] = time.sleep):
        self.base_url = normalize_url(base_url)
        self.token = token
        self.transport = transport or UrllibTransport()
        self.timeout = timeout
        self._sleep = sleep

    # -- bas niveau -----------------------------------------------------------
    def _call(self, method: str, path: str, *, json_body=None, raw_body: Optional[bytes] = None,
              content_type: Optional[str] = None, auth: bool = True, expect=(200, 201, 202, 204)) -> Response:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        body = raw_body
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        if auth and self.token:
            headers["Authorization"] = "Bearer " + self.token
        r = self.transport.request(method, self.base_url + path, headers, body, self.timeout)
        if r.status not in expect:
            msg, payload = "", None
            try:
                payload = r.json()
                msg = (payload or {}).get("message", "")
            except Exception:
                msg = r.body[:200].decode("utf-8", "replace")
            raise ApiError(r.status, msg or "erreur", payload)
        return r

    # -- authentification -----------------------------------------------------
    def generate_token(self, description: str = "gopro2panoramax") -> dict:
        """Cree un jeton non reclame. A faire valider par l'utilisateur dans le navigateur."""
        from urllib.parse import quote

        return self._call("POST", "/api/auth/tokens/generate?description=" + quote(description), auth=False).json()

    def claim_url(self, token_info: dict) -> str:
        for link in token_info.get("links", []):
            if link.get("rel") == "claim":
                return link["href"]
        return "%s/api/auth/tokens/%s/claim" % (self.base_url, token_info["id"])

    def me(self) -> dict:
        return self._call("GET", "/api/users/me").json()

    # -- envoi ----------------------------------------------------------------
    def create_upload_set(self, title: str, estimated_nb_files: Optional[int] = None, visibility: Optional[str] = None,
                          semantics: Optional[List[dict]] = None, **extra) -> dict:
        body = {"title": title}
        if estimated_nb_files is not None:
            body["estimated_nb_files"] = estimated_nb_files
        if visibility:
            body["visibility"] = visibility
        if semantics:
            body["semantics"] = [dict(s, action=s.get("action", "add")) for s in semantics]
        body.update({k: v for k, v in extra.items() if v is not None})
        return self._call("POST", "/api/upload_sets", json_body=body).json()

    def add_file(self, upload_set_id: str, path: str, is_blurred: bool = False, retries: int = 3) -> Optional[dict]:
        """Envoie un JPEG. Retourne None si le serveur le connait deja (409)."""
        with open(path, "rb") as f:
            content = f.read()
        ctype = mimetypes.guess_type(path)[0] or "image/jpeg"
        body, header = build_multipart({"isBlurred": "true" if is_blurred else "false"}, "file",
                                       os.path.basename(path), content, ctype)
        delay = 2.0
        for attempt in range(retries):
            try:
                return self._call("POST", "/api/upload_sets/%s/files" % upload_set_id,
                                  raw_body=body, content_type=header).json()
            except ApiError as e:
                if e.status == 409:
                    return None
                if e.status < 500 or attempt == retries - 1:
                    raise
            except OSError:
                if attempt == retries - 1:
                    raise
            self._sleep(delay)
            delay *= 2
        return None

    def list_files(self, upload_set_id: str) -> List[dict]:
        return (self._call("GET", "/api/upload_sets/%s/files" % upload_set_id).json() or {}).get("files", [])

    def complete_upload_set(self, upload_set_id: str) -> dict:
        return self._call("POST", "/api/upload_sets/%s/complete" % upload_set_id).json()

    def get_upload_set(self, upload_set_id: str) -> dict:
        return self._call("GET", "/api/upload_sets/%s" % upload_set_id).json()

    def wait_ready(self, upload_set_id: str, timeout: float = 600.0, poll: float = 5.0,
                   on_status: Optional[Callable[[dict], None]] = None) -> dict:
        t0 = time.time()
        while True:
            st = self.get_upload_set(upload_set_id)
            if on_status:
                on_status(st)
            if st.get("ready") or time.time() - t0 > timeout:
                return st
            self._sleep(poll)

    # -- gestion des envois ---------------------------------------------------
    # Le filtre "tout" n'est pas donne en exemple par la specification (elle dit :
    # filtre vide ou filtre qui matche tout) : on essaie le second puis le premier.
    ALL_FILTER = "completed = TRUE OR completed = FALSE"

    def list_upload_sets(self, limit: int = 100, include_dispatched: bool = True) -> List[dict]:
        from urllib.parse import quote

        base = "/api/users/me/upload_sets?limit=%d" % limit
        if not include_dispatched:
            return (self._call("GET", base).json() or {}).get("upload_sets", [])
        try:
            r = self._call("GET", base + "&filter=" + quote(self.ALL_FILTER))
        except ApiError as e:
            if e.status not in (400, 422):
                raise
            r = self._call("GET", base + "&filter=")
        return (r.json() or {}).get("upload_sets", [])

    def list_my_collections(self, limit: int = 100, sortby: str = "-created") -> List[dict]:
        """Sequences de l'utilisateur. Les sequences sont portees par les `links` (rel=child)."""
        try:
            data = self._call("GET", "/api/users/me/collection?limit=%d&sortby=%s" % (limit, sortby)).json() or {}
        except ApiError as e:
            # Verifie sur panoramax.ign.fr : un compte sans aucune sequence recoit 404 "No data loaded for user".
            if e.status == 404:
                return []
            raise
        out = []
        for link in data.get("links", []):
            if link.get("rel") != "child":
                continue
            item = dict(link)
            item.setdefault("id", link.get("id") or link.get("href", "").rstrip("/").split("/")[-1])
            out.append(item)
        return out

    def get_collection(self, collection_id: str) -> dict:
        return self._call("GET", "/api/collections/%s" % collection_id).json()

    def collection_status(self, collection_id: str) -> dict:
        return self._call("GET", "/api/collections/%s/geovisio_status" % collection_id, auth=False).json()

    def delete_upload_set(self, upload_set_id: str) -> None:
        """Supprime le lot, toutes ses images, et marque ses sequences comme supprimees."""
        self._call("DELETE", "/api/upload_sets/%s" % upload_set_id)

    def delete_collection(self, collection_id: str) -> None:
        """Supprime une sequence et ses images (masquees tout de suite, effacees ensuite)."""
        self._call("DELETE", "/api/collections/%s" % collection_id)

    def patch_upload_set(self, upload_set_id: str, **fields) -> dict:
        return self._call("PATCH", "/api/upload_sets/%s" % upload_set_id, json_body=fields).json()

    def patch_collection(self, collection_id: str, **fields) -> dict:
        return self._call("PATCH", "/api/collections/%s" % collection_id, json_body=fields).json()

    # -- lecture (retour dans QGIS) -------------------------------------------
    def collection_items(self, collection_id: str, limit: int = 1000) -> dict:
        return self._call("GET", "/api/collections/%s/items?limit=%d" % (collection_id, limit)).json()
