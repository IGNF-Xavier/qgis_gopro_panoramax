"""Operations de haut niveau partagees par la CLI et le plugin QGIS (Python pur)."""
from __future__ import annotations

import json
import os
from typing import Callable, List, Optional

from .history import UploadHistory
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .gpmf import TelemetryError, read_telemetry
from .track import (GpsPoint, clip_window, densify, diagnose_gps, estimate_video_start, filter_points, load_gpx,
                    shift_time)

from .panoramax_api import ApiError, PanoramaxClient

STATE_FILE = ".gopro2panoramax_upload.json"
Log = Callable[[str], None]


class Cancelled(Exception):
    pass


def state_label(us: dict) -> str:
    st = us.get("items_status") or {}
    if not us.get("completed"):
        return "envoi incomplet"
    bad = (st.get("broken") or 0) + (st.get("rejected") or 0)
    if bad:
        return "ERREURS (%d)" % bad
    if us.get("ready"):
        return "pret"
    return "traitement %d/%d" % (st.get("prepared") or 0, us.get("nb_items") or 0)


def list_rows(client: PanoramaxClient, history: UploadHistory, limit: int = 100,
              include_deleted: bool = False, log: Optional[Log] = None) -> List[dict]:
    """Lots du serveur croises avec le journal local, du plus recent au plus ancien."""
    rows, seen, server_ok = [], set(), True
    try:
        sets = client.list_upload_sets(limit=limit)
    except ApiError as e:
        if log:
            log("Liste du serveur indisponible (%s) : journal local seul." % e)
        sets, server_ok = [], False
    for us in sets:
        seen.add(us["id"])
        if us.get("items_status") is None and us.get("completed"):
            # Verifie sur panoramax.ign.fr : la liste ne calcule ni `ready` ni `items_status`, le detail oui.
            try:
                us = client.get_upload_set(us["id"])
            except ApiError:
                pass
        loc = history.find(client.base_url, us["id"]) or {}
        rows.append({
            "id": us["id"], "titre": us.get("title", ""), "cree": (us.get("created_at") or "")[:16].replace("T", " "),
            "images": us.get("nb_items", 0), "etat": state_label(us),
            "visibilite": us.get("visibility") or "(defaut)",
            "sequences": [c["id"] for c in us.get("associated_collections") or []],
            "dossier": loc.get("folder", ""),
        })
    for e in history.all(client.base_url):
        if e["upload_set_id"] in seen:
            continue
        if e.get("status") == "supprime" and not include_deleted:
            continue
        etat = e.get("status", "?") if not server_ok else (
            "supprime" if e.get("status") == "supprime" else "absent du serveur")
        rows.append({"id": e["upload_set_id"], "titre": e.get("title", ""), "cree": e.get("created", "")[:16].replace("T", " "),
                     "images": e.get("nb_files", 0), "etat": etat, "visibilite": "?", "sequences": [],
                     "dossier": e.get("folder", "")})
    rows.sort(key=lambda r: r["cree"], reverse=True)
    return rows


def jpeg_files(folder: str) -> List[str]:
    names = [n for n in os.listdir(folder) if n.lower().endswith((".jpg", ".jpeg"))]
    return [os.path.join(folder, n) for n in sorted(names)]


def upload_folder(client: PanoramaxClient, folder: str, files: List[str], title: str,
                  visibility: Optional[str] = None, semantics: Optional[List[dict]] = None,
                  history: Optional[UploadHistory] = None, log: Log = lambda m: None,
                  progress: Callable[[int, int], None] = lambda d, t: None,
                  should_cancel: Callable[[], bool] = lambda: False) -> str:
    """Envoie `files`, reprend un envoi interrompu, termine le lot. Retourne l'id du lot."""
    history = history or UploadHistory()
    state_path = os.path.join(folder, STATE_FILE)
    state = {}
    if os.path.exists(state_path):
        try:
            with open(state_path, encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, ValueError):
            state = {}
        if state.get("api_url") != client.base_url:
            state = {}
    us_id = state.get("upload_set_id")
    if us_id:
        try:
            client.get_upload_set(us_id)
            log("Reprise du lot %s" % us_id)
        except ApiError as e:
            if e.status != 404:
                raise
            log("Le lot precedent n'existe plus sur le serveur : nouveau lot.")
            us_id = None
    if not us_id:
        us = client.create_upload_set(title, estimated_nb_files=len(files), visibility=visibility,
                                      semantics=semantics or None)
        us_id = us["id"]
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump({"api_url": client.base_url, "upload_set_id": us_id}, f)
        history.add(client.base_url, us_id, title, folder, len(files))
        log("Lot cree : %s" % us_id)
    done = {x["file_name"] for x in client.list_files(us_id)}
    todo = [p for p in files if os.path.basename(p) not in done]
    log("%d deja envoyees, %d a envoyer" % (len(done), len(todo)))
    for i, path in enumerate(todo, 1):
        if should_cancel():
            raise Cancelled("Envoi interrompu : relancez pour reprendre.")
        client.add_file(us_id, path)
        progress(i, len(todo))
    client.complete_upload_set(us_id)
    history.update(client.base_url, us_id, status="envoye")
    return us_id


def set_visibility(client: PanoramaxClient, upload_set_id: str, visibility: str) -> int:
    """Change la visibilite du lot et de ses sequences. Retourne le nombre de sequences."""
    us = client.get_upload_set(upload_set_id)
    client.patch_upload_set(us["id"], visibility=visibility)
    cols = us.get("associated_collections") or []
    for c in cols:
        client.patch_collection(c["id"], visibility=visibility)
    return len(cols)


REJECT_DIR = "_flous"
SHARPNESS_CSV = "sharpness.csv"


def filter_folder(folder: str, ratio: float = 0.5, min_score: float = 80.0, window: int = 7, apply: bool = True,
                  progress: Callable[[int, int], None] = lambda d, t: None,
                  should_cancel: Callable[[], bool] = lambda: False,
                  scorer: Optional[Callable[[str], float]] = None) -> dict:
    """Mesure la nettete des JPEG ; ecrit sharpness.csv ; deplace les floues dans `_flous/` si `apply`.

    Retourne {"total": n, "rejected": [(nom, score, raison)]}.
    `scorer(chemin) -> score` : par defaut Pillow ; le plugin QGIS fournit une version QImage + numpy.
    """
    from .sharpness import classify, sharpness_of_file

    scorer = scorer or sharpness_of_file
    files = jpeg_files(folder)
    scores = []
    for i, p in enumerate(files, 1):
        if should_cancel():
            raise Cancelled("Mesure interrompue.")
        scores.append(scorer(p))
        progress(i, len(files))
    reasons = classify(scores, min_score=min_score, ratio=ratio, window=window)
    rejected = [(os.path.basename(p), s, r) for p, s, r in zip(files, scores, reasons) if r]
    with open(os.path.join(folder, SHARPNESS_CSV), "w", encoding="utf-8") as f:
        f.write("file;score;verdict\n")
        for p, s, r in zip(files, scores, reasons):
            f.write("%s;%.0f;%s\n" % (os.path.basename(p), s, r or "ok"))
    if apply and rejected:
        rdir = os.path.join(folder, REJECT_DIR)
        os.makedirs(rdir, exist_ok=True)
        for name, _, _ in rejected:
            os.replace(os.path.join(folder, name), os.path.join(rdir, name))
        gj = os.path.join(folder, "images.geojson")
        if os.path.exists(gj):
            with open(gj, encoding="utf-8") as f:
                data = json.load(f)
            names = {n for n, _, _ in rejected}
            data["features"] = [x for x in data["features"] if x["properties"].get("file") not in names]
            with open(gj, "w", encoding="utf-8") as f:
                json.dump(data, f)
    return {"total": len(files), "rejected": rejected}


# -- trace ------------------------------------------------------------------

class TrackError(Exception):
    """Aucune trace exploitable pour cette video (message deja explicite)."""


@dataclass
class Resolved:
    points: List[GpsPoint]  # filtres, decales, prets a echantillonner
    raw: List[GpsPoint]  # points bruts de la source retenue
    device: str
    source: str  # "camera" ou "GPX"
    notes: List[str] = field(default_factory=list)
    why: Optional[str] = None  # diagnostic de la trace camera si elle est inutilisable


def resolve_track(video: str, gpx: Optional[str] = None, mode: str = "auto", offset_ms: float = 0.0,
                  start_utc: Optional[str] = None, max_dop: float = 5.0) -> Resolved:
    """Choisit la trace : GPS de la camera, ou GPX en repli (ou a la demande).

    --gps-source auto (defaut) : camera si >= 80 % des points sont valides, sinon GPX s'il est fourni.
    """
    name = os.path.basename(video)
    offset = offset_ms / 1000.0
    if mode == "gpx" and not gpx:
        raise TrackError("Source GPX demandee sans fichier GPX.")
    notes: List[str] = []
    tel, cam_raw, device, duration = None, [], "", None
    try:
        tel = read_telemetry(video)
        cam_raw, device, duration = tel.gps, tel.device, tel.duration
    except TelemetryError as e:
        if not gpx:
            raise TrackError("%s : %s" % (name, e))
        notes.append("telemetrie GoPro absente")
    cam_kept = filter_points(shift_time(cam_raw, offset), max_dop=max_dop) if cam_raw else []
    cam_pct = 100.0 * len(cam_kept) / len(cam_raw) if cam_raw else 0.0
    cam_ok = len(cam_kept) >= 2 and cam_pct >= 80.0
    why = diagnose_gps(cam_raw, cam_kept, max_dop) if cam_raw else None
    if tel is not None and not tel.has_gps_stream:
        why = ("La telemetrie existe (%s) mais SANS GPS :\n"
               "  - GPS desactive dans la camera ? (Preferences > Regional > GPS)\n"
               "  - fichier retraite apres la camera (export Quik...) ?" % (device or "appareil inconnu"))

    use_gpx = mode == "gpx" or (mode == "auto" and bool(gpx) and not cam_ok)
    if not use_gpx:
        if len(cam_kept) < 2:
            raise TrackError("%s : trace GPS de la camera inexploitable.\n%s\n"
                             "Vous pouvez fournir une trace de secours : --gpx <fichier.gpx>."
                             % (name, why or "Aucun point valide."))
        if not cam_ok:
            notes.append("ATTENTION : seulement %.0f %% de points GPS valides, trace lacunaire." % cam_pct)
        return Resolved(cam_kept, cam_raw, device, "camera", notes, why)

    # -- repli GPX ------------------------------------------------------------
    if mode == "auto" and why:
        notes.append("GPS camera inutilisable -> trace GPX utilisee.")
    start = None
    if start_utc:
        start = datetime.fromisoformat(start_utc.replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
    else:
        start = estimate_video_start(cam_raw)
        if start is None:
            raise TrackError("%s : impossible de deduire l'heure de debut de la video.\n"
                             "Indiquez-la avec --start (UTC, ex. 2026-12-03T06:15:00Z)." % name)
        notes.append("debut de video deduit de l'horloge de la camera : %s (precision ~1-2 s ; "
                     "ajustez avec --offset-ms)" % start.strftime("%Y-%m-%d %H:%M:%S UTC"))
    try:
        raw = shift_time(load_gpx(gpx, start), offset)
    except (OSError, ValueError) as e:
        raise TrackError("GPX illisible : %s" % e)
    inside = clip_window(raw, 0.0, duration if duration else float("inf"))
    if len(inside) < 2:
        raise TrackError("%s : la trace GPX ne recouvre pas la video (debut deduit : %s). Verifiez --start."
                         % (name, start.isoformat()))
    kept = densify(filter_points(inside, max_dop=max_dop))
    gaps = [b.t - a.t for a, b in zip(inside, inside[1:])]
    notes.append("trace GPX : %d points dans la video, plus grand trou %.0f s%s"
                 % (len(inside), max(gaps), " (non comble)" if max(gaps) > 5 else ""))
    return Resolved(kept, inside, device, "GPX", notes, why)


