"""Ligne de commande : inspect, extract, login, logout, whoami, upload, status."""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional

from . import __version__
from .auth import AuthError, FileTokenStore, login, login_with_token
from .export import frames_geojson, quality_summary, track_geojson
from .gpmf import TelemetryError, read_telemetry
from . import service
from .history import UploadHistory
from .panoramax_api import KNOWN_INSTANCES, ApiError, PanoramaxClient, licence_for, normalize_url
from .track import (GpsPoint, clip_window, densify, diagnose_gps, estimate_video_start, filter_points, load_gpx,
                    select_frames, shift_time)

DEFAULT_API = "ign"
STATE_FILE = service.STATE_FILE
VISIBILITIES = ["anyone", "logged-only", "owner-only"]
_transport = None  # remplace le transport HTTP (tests)


def _out(msg: str = "") -> None:
    print(msg, flush=True)


def _expand(paths: List[str]) -> List[str]:
    files: List[str] = []
    for p in paths:
        hits = sorted(glob.glob(p)) or [p]
        files.extend(hits)
    for f in files:
        if not os.path.isfile(f):
            raise SystemExit("Fichier introuvable : %s" % f)
    return files


TrackError = service.TrackError
Resolved = service.Resolved


def resolve_track(video: str, args) -> Resolved:
    return service.resolve_track(video, gpx=getattr(args, "gpx", None), mode=getattr(args, "gps_source", "auto"),
                                 offset_ms=args.offset_ms, start_utc=getattr(args, "start", None), max_dop=args.max_dop)


# ------------------------------------------------------------------ inspect --

def cmd_inspect(args) -> int:
    rc = 0
    for video in _expand(args.videos):
        try:
            r = resolve_track(video, args)
        except TrackError as e:
            _out("%s" % e)
            rc = 1
            continue
        q = quality_summary(r.raw, r.points)
        _out("%s  [%s, trace %s]" % (os.path.basename(video), r.device or "?", r.source))
        for note in r.notes:
            _out("  - " + note)
        if r.source == "camera":
            _out("  echantillons : %d, utilisables : %d (%.1f %%)" % (q["samples"], q["kept"], q["kept_pct"]))
        else:
            _out("  points GPX dans la video : %d (%d apres interpolation)" % (q["samples"], q["kept"]))
        _out("  distance parcourue : %.0f m" % q["length_m"])
        if q["start_utc"]:
            _out("  de %s a %s (UTC)" % (q["start_utc"], q["end_utc"]))
        if r.source == "camera" and q["kept_pct"] < 80:
            _out("  ATTENTION : moins de 80 % de points utilisables, trace peu fiable.")
        if r.source == "GPX" and r.why:
            _out("  (GPS camera ecarte : " + r.why.split("\n")[0].rstrip(":") + ")")
        if args.geojson:
            with open(args.geojson, "w", encoding="utf-8") as f:
                json.dump(track_geojson(r.points, os.path.basename(video)), f)
            _out("  trace ecrite : %s" % args.geojson)
    return rc


# ------------------------------------------------------------------ extract --

def cmd_extract(args) -> int:
    videos = _expand(args.videos)
    os.makedirs(args.output, exist_ok=True)
    all_items = []
    all_kept = []
    index = 1
    for video in videos:
        try:
            r = resolve_track(video, args)
        except TrackError as e:
            raise SystemExit(str(e))
        pts, device = r.points, r.device
        for note in r.notes:
            _out("  - " + note)
        plans = select_frames(pts, every_m=args.every, min_speed=args.min_speed)
        _out("%s : trace %s, %d points, %d images prevues (1 tous les %g m)"
             % (os.path.basename(video), r.source, len(pts), len(plans), args.every))
        if not plans:
            raise SystemExit("%s : aucune image prevue (immobile ? essayez --min-speed 0.2)." % os.path.basename(video))
        all_kept.extend(pts)
        if args.dry_run:
            all_items.extend((p, "plan_%06d.jpg" % (index + i)) for i, p in enumerate(plans))
            index += len(plans)
            continue
        from .frames import extract_frames

        def progress(done, total):
            if done % 25 == 0 or done == total:
                _out("  %d / %d images" % (done, total))

        written = extract_frames(video, plans, args.output, start_index=index, quality=args.quality,
                                 model=args.model or device.replace("GoPro", "").strip(),
                                 heading_offset=args.heading_offset, progress=progress)
        index += len(written)
        all_items.extend(written)
    with open(os.path.join(args.output, "track.geojson"), "w", encoding="utf-8") as f:
        json.dump(track_geojson(all_kept, "trace"), f)
    with open(os.path.join(args.output, "images.geojson"), "w", encoding="utf-8") as f:
        json.dump(frames_geojson(all_items), f)
    _out("%s %d images. Couches QGIS : track.geojson et images.geojson dans %s"
         % ("Prevu :" if args.dry_run else "Ecrit :", len(all_items), args.output))
    if not args.dry_run and not args.no_blur_filter and all_items:
        _filter_folder(args.output, args.blur_ratio, args.min_sharpness, 7, apply=True)
    return 0


# ------------------------------------------------------------------- geotag --

def cmd_geotag(args) -> int:
    from .geotag import geotag_folder, load_track

    try:
        points = load_track(args.gpx)
    except (OSError, ValueError) as e:
        raise SystemExit("GPX illisible : %s" % e)
    if len(points) < 2:
        raise SystemExit("Le GPX contient moins de 2 points horodates.")
    out = args.output or os.path.normpath(args.folder) + "_geotagues"
    try:
        res = service_geotag(args, points, out)
    except ValueError as e:
        raise SystemExit(str(e))
    for n in res.notes:
        _out("  - " + n)
    _out("Images : %d. Geotaguees : %d, deja positionnees : %d, hors de la trace : %d, sans heure : %d."
         % (res.total, len(res.tagged), len(res.already_gps), len(res.outside_track), len(res.no_time)))
    if res.outside_track:
        _out("  Hors trace (verifiez --tz et --clock-offset) : %s%s" % (", ".join(res.outside_track[:5]),
                                                                       " ..." if len(res.outside_track) > 5 else ""))
    if res.tagged:
        with open(os.path.join(out, "images.geojson"), "w", encoding="utf-8") as f:
            json.dump(frames_geojson(res.tagged), f)
        with open(os.path.join(out, "track.geojson"), "w", encoding="utf-8") as f:
            json.dump(track_geojson([p for p in points if res.tagged[0][0].point.utc.timestamp() - 600 <= p.t
                                     <= res.tagged[-1][0].point.utc.timestamp() + 600], "trace"), f)
    _out("Copies ecrites dans %s (originaux intacts). Ensuite : upload \"%s\"" % (out, out))
    return 0 if res.tagged or res.already_gps else 1


def service_geotag(args, points, out):
    from .geotag import geotag_folder

    return geotag_folder(args.folder, out, points, tz_hours=args.tz, clock_offset_s=args.clock_offset,
                         overwrite_gps=args.overwrite_gps, max_gap_s=args.max_gap)


# ------------------------------------------------------------------- filter --

REJECT_DIR = service.REJECT_DIR
SHARPNESS_CSV = service.SHARPNESS_CSV


def _filter_folder(folder: str, ratio: float, min_score: float, window: int, apply: bool) -> int:
    """Mesure la nettete des JPEG du dossier ; deplace les images floues dans `_flous/`."""
    if not service.jpeg_files(folder):
        raise SystemExit("Aucun JPEG dans %s." % folder)
    res = service.filter_folder(folder, ratio, min_score, window, apply,
                                progress=lambda i, n: _out("  nettete mesuree : %d / %d" % (i, n)) if i % 100 == 0 else None)
    n, bad = res["total"], res["rejected"]
    _out("Nettete : %d images, %d jugees floues (%.0f %%). Detail : %s" % (n, len(bad), 100.0 * len(bad) / n, SHARPNESS_CSV))
    if not apply:
        _out("Simulation : rien n'a ete deplace (relancez sans --dry-run).")
    elif bad:
        _out("Images floues deplacees dans %s (remettez-en dans le dossier pour les envoyer quand meme)." % REJECT_DIR)
    return 0


def cmd_filter(args) -> int:
    return _filter_folder(args.folder, args.blur_ratio, args.min_sharpness, args.window, apply=not args.dry_run)


# --------------------------------------------------------------------- auth --

def _client(args, with_token=True) -> PanoramaxClient:
    url = normalize_url(args.api_url)
    client = PanoramaxClient(url, transport=_transport)
    if with_token:
        client.token = args.token or os.environ.get("PANORAMAX_TOKEN") or FileTokenStore().load(url)
    return client


def cmd_login(args) -> int:
    client = _client(args, with_token=False)
    store = FileTokenStore()
    try:
        if args.token:
            user = login_with_token(client, store, args.token)
        else:
            _out("Ouverture du navigateur pour valider la connexion a %s ..." % client.base_url)

            def open_browser(url):
                _out("Si rien ne s'ouvre, allez sur : %s" % url)
                webbrowser.open(url)

            user = login(client, store, open_browser,
                         on_wait=lambda s: None if int(s) % 20 else _out("  en attente de la validation (%d s)..." % s))
    except (AuthError, ApiError) as e:
        raise SystemExit("Echec de la connexion : %s" % e)
    _out("Connecte en tant que %s." % user.get("name", "?"))
    return 0


def cmd_logout(args) -> int:
    FileTokenStore().delete(normalize_url(args.api_url))
    _out("Jeton local supprime (il reste valide cote serveur tant qu'il n'est pas revoque sur votre profil).")
    return 0


def cmd_whoami(args) -> int:
    client = _client(args)
    if not client.token:
        raise SystemExit("Non connecte : lancez `login`.")
    try:
        me = client.me()
    except ApiError as e:
        raise SystemExit("Jeton refuse : %s" % e)
    _out("%s sur %s" % (me.get("name"), client.base_url))
    return 0


# ------------------------------------------------------------------- upload --

def cmd_upload(args) -> int:
    folder = args.folder
    files = sorted(glob.glob(os.path.join(folder, "*.jpg")) + glob.glob(os.path.join(folder, "*.jpeg")))
    if not files:
        raise SystemExit("Aucun JPEG dans %s." % folder)
    client = _client(args)
    if not client.token:
        raise SystemExit("Non connecte : lancez `login --api-url %s` d'abord." % args.api_url)
    licence = licence_for(client.base_url)
    _out("Instance : %s" % client.base_url)
    _out("Images : %d (dans %s)" % (len(files), folder))
    if not os.path.exists(os.path.join(folder, SHARPNESS_CSV)):
        _out("Note : nettete non verifiee (pas de %s) ; `filter %s` ecarte les images floues." % (SHARPNESS_CSV, folder))
    _out("Licence appliquee par l'instance : %s" % (licence or "inconnue - verifiez les conditions du site"))
    _out("Visibilite : %s. Le flou des visages et plaques est applique par le serveur."
         % (args.visibility or "celle par defaut de votre compte/instance"))
    _confirm("Envoyer ?", args.yes)
    semantics = [dict(zip(("key", "value"), s.split("=", 1))) for s in args.semantic]
    title = args.title or os.path.basename(os.path.abspath(folder))
    try:
        us_id = service.upload_folder(
            client, folder, files, title, visibility=args.visibility, semantics=semantics, history=UploadHistory(),
            log=_out, progress=lambda i, n: _out("  %d / %d" % (i, n)) if i % 10 == 0 or i == n else None)
        _out("Envoi termine. Traitement par le serveur...")
        if args.wait:
            st = client.wait_ready(us_id, on_status=lambda s: _out("  pret : %s, %s" % (s.get("ready"), s.get("items_status"))))
            _out("Termine." if st.get("ready") else "Traitement encore en cours : suivez avec `status %s`." % us_id)
    except ApiError as e:
        raise SystemExit("Erreur API : %s (relancez la meme commande pour reprendre)." % e)
    _out("Suivi : python -m gopro2panoramax status %s --api-url %s" % (us_id, args.api_url))
    return 0


def cmd_status(args) -> int:
    client = _client(args)
    try:
        st = client.get_upload_set(args.upload_set_id)
    except ApiError as e:
        raise SystemExit("Erreur API : %s" % e)
    _out("Lot %s : pret=%s, images=%s" % (st.get("id"), st.get("ready"), st.get("nb_items")))
    _out("Etats : %s" % json.dumps(st.get("items_status"), ensure_ascii=False))
    for c in st.get("associated_collections", []):
        _out("Sequence : %s/api/collections/%s (%s images)" % (client.base_url, c.get("id"), c.get("nb_items")))
    return 0


# ------------------------------------------------------------------ gestion --

def _confirm(question: str, yes: bool) -> None:
    if yes:
        return
    if not sys.stdin or not sys.stdin.isatty():
        raise SystemExit("Confirmation requise : relancez avec --yes.")
    try:
        answer = input(question + " [o/N] ")
    except EOFError:
        raise SystemExit("Confirmation requise : relancez avec --yes.")
    if answer.strip().lower() not in ("o", "oui", "y", "yes"):
        raise SystemExit("Annule.")


def _need_token(args) -> PanoramaxClient:
    client = _client(args)
    if not client.token:
        raise SystemExit("Non connecte : lancez `login --api-url %s` d'abord." % args.api_url)
    return client


_state_label = service.state_label


def cmd_list(args) -> int:
    client = _need_token(args)
    history = UploadHistory()
    rows = service.list_rows(client, history, limit=args.limit, include_deleted=args.history, log=_out)
    if args.json:
        _out(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        _out("Aucun envoi.")
        return 0
    _out("%-36s  %-16s  %-22s  %6s  %-18s  %s" % ("ID du lot", "Cree (UTC)", "Titre", "Images", "Etat", "Visibilite"))
    for r in rows:
        _out("%-36s  %-16s  %-22s  %6s  %-18s  %s" % (r["id"], r["cree"], r["titre"][:22], r["images"], r["etat"], r["visibilite"]))
    _out("")
    _out("Details : show <id>   Visibilite : visibility <id> <valeur>   Suppression : delete <id>")
    return 0


def cmd_show(args) -> int:
    client = _need_token(args)
    try:
        us = client.get_upload_set(args.upload_set_id)
    except ApiError as e:
        raise SystemExit("Lot introuvable ou inaccessible : %s" % e)
    _out("Lot : %s" % us.get("id"))
    _out("Titre : %s" % us.get("title"))
    _out("Cree le : %s" % us.get("created_at"))
    _out("Etat : %s (images : %s, visibilite : %s)" % (_state_label(us), us.get("nb_items"), us.get("visibility") or "defaut"))
    _out("Statuts des images : %s" % json.dumps(us.get("items_status"), ensure_ascii=False))
    loc = UploadHistory().find(client.base_url, us.get("id", ""))
    if loc:
        _out("Dossier source : %s" % loc.get("folder"))
    for c in us.get("associated_collections") or []:
        _out("Sequence : %s  (%s images)  %s/api/collections/%s" % (c.get("id"), c.get("nb_items"), client.base_url, c.get("id")))
    try:
        rejected = [f for f in client.list_files(us["id"]) if f.get("rejected")]
    except ApiError:
        rejected = []
    if rejected:
        _out("Images refusees : %d" % len(rejected))
        for f in rejected[:10]:
            r = f["rejected"]
            _out("  %s : %s (%s)" % (f.get("file_name"), r.get("message") or r.get("reason"), r.get("severity")))
    _out("")
    _out("Actions possibles :")
    _out("  visibility %s anyone|logged-only|owner-only" % us.get("id"))
    _out("  delete %s            (supprime le lot, ses images et ses sequences)" % us.get("id"))
    for c in us.get("associated_collections") or []:
        _out("  delete-sequence %s   (supprime seulement cette sequence)" % c.get("id"))
    return 0


def cmd_visibility(args) -> int:
    client = _need_token(args)
    try:
        us = client.get_upload_set(args.upload_set_id)
    except ApiError as e:
        raise SystemExit("Lot introuvable ou inaccessible : %s" % e)
    if args.visibility == "anyone":
        _confirm("Rendre ce lot (%s images) visible par tout le monde ?" % us.get("nb_items"), args.yes)
    try:
        client.patch_upload_set(us["id"], visibility=args.visibility)
        for c in us.get("associated_collections") or []:
            client.patch_collection(c["id"], visibility=args.visibility)
    except ApiError as e:
        raise SystemExit("Modification refusee : %s" % e)
    _out("Visibilite : %s (lot et %d sequence(s))." % (args.visibility, len(us.get("associated_collections") or [])))
    return 0


def _forget_local_state(history: UploadHistory, api_url: str, upload_set_id: str) -> None:
    entry = history.update(api_url, upload_set_id, status="supprime")
    folder = (entry or {}).get("folder")
    if not folder:
        return
    path = os.path.join(folder, STATE_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            same = json.load(f).get("upload_set_id") == upload_set_id
        if same:  # sinon un nouvel `upload` tenterait de reprendre un lot supprime
            os.remove(path)  # (fichier ferme avant : Windows refuse de supprimer un fichier ouvert)
    except (OSError, ValueError):
        pass


def cmd_delete(args) -> int:
    client = _need_token(args)
    try:
        us = client.get_upload_set(args.upload_set_id)
    except ApiError as e:
        raise SystemExit("Lot introuvable ou inaccessible : %s" % e)
    cols = us.get("associated_collections") or []
    _out("Lot : %s  \"%s\"  (%s images, %d sequence(s))" % (us.get("id"), us.get("title"), us.get("nb_items"), len(cols)))
    _confirm("Supprimer DEFINITIVEMENT ce lot, ses images et ses sequences sur %s ? (irreversible)" % client.base_url, args.yes)
    try:
        client.delete_upload_set(us["id"])
    except ApiError as e:
        raise SystemExit("Suppression refusee : %s" % e)
    _forget_local_state(UploadHistory(), client.base_url, us["id"])
    _out("Lot supprime. Les images disparaissent de la carte ; l'effacement definitif des fichiers est asynchrone.")
    return 0


def cmd_delete_sequence(args) -> int:
    client = _need_token(args)
    try:
        col = client.get_collection(args.collection_id)
    except ApiError as e:
        raise SystemExit("Sequence introuvable ou inaccessible : %s" % e)
    n = (col.get("stats:items") or {}).get("count", "?")
    _out("Sequence : %s  \"%s\"  (%s images)" % (args.collection_id, col.get("title"), n))
    _confirm("Supprimer DEFINITIVEMENT cette sequence et ses images sur %s ? (irreversible)" % client.base_url, args.yes)
    try:
        client.delete_collection(args.collection_id)
    except ApiError as e:
        raise SystemExit("Suppression refusee : %s" % e)
    _out("Sequence supprimee (images masquees tout de suite, effacees ensuite).")
    return 0


# --------------------------------------------------------------------- main --

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gopro2panoramax", description="Videos GoPro -> images geolocalisees -> Panoramax")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def track_opts(sp):
        sp.add_argument("--max-dop", type=float, default=5.0, help="DOP maximal accepte (defaut 5)")
        sp.add_argument("--offset-ms", type=float, default=0.0,
                        help="decale la trace dans la video, en ms (positif = plus tard ; defaut 0)")
        sp.add_argument("--gpx", help="trace GPX de secours (ex. telephone), utilisee si le GPS camera est mauvais")
        sp.add_argument("--gps-source", choices=["auto", "camera", "gpx"], default="auto",
                        help="auto : camera si >= 80 %% de points valides, sinon le GPX (defaut) ; "
                             "gpx : forcer le GPX ; camera : ignorer le GPX")
        sp.add_argument("--start", help="heure UTC de debut de la video pour caler le GPX "
                                        "(defaut : deduite de l'horloge de la camera)")

    s = sub.add_parser("inspect", help="verifier la telemetrie GPS d'une ou plusieurs videos")
    s.add_argument("videos", nargs="+")
    s.add_argument("--geojson", help="ecrire la trace en GeoJSON")
    track_opts(s)
    s.set_defaults(func=cmd_inspect)

    s = sub.add_parser("extract", help="extraire des images geotaguees")
    s.add_argument("videos", nargs="+")
    s.add_argument("-o", "--output", required=True, help="dossier de sortie")
    s.add_argument("--every", type=float, default=5.0, help="une image tous les N metres (defaut 5)")
    s.add_argument("--min-speed", type=float, default=0.5, help="vitesse mini en m/s pour avancer (defaut 0.5)")
    s.add_argument("--quality", type=int, default=92, help="qualite JPEG (defaut 92)")
    s.add_argument("--heading-offset", type=float, default=0.0, help="correction du cap en degres")
    s.add_argument("--model", help="modele de camera ecrit dans l'EXIF (defaut : lu dans la video)")
    s.add_argument("--dry-run", action="store_true", help="planifier sans extraire d'images")
    s.add_argument("--no-blur-filter", action="store_true", help="ne pas ecarter les images floues")
    s.add_argument("--blur-ratio", type=float, default=0.5,
                   help="ecarter une image dont la nettete < ratio x celle de ses voisines (defaut 0.5)")
    s.add_argument("--min-sharpness", type=float, default=80.0,
                   help="seuil absolu de nettete (defaut 80 ; 0 = desactive)")
    track_opts(s)
    s.set_defaults(func=cmd_extract)

    s = sub.add_parser("geotag", help="geotaguer des images d'une autre source avec un GPX (copies, originaux intacts)")
    s.add_argument("folder", help="dossier de JPEG avec heure de prise de vue (EXIF)")
    s.add_argument("--gpx", required=True, help="trace GPX couvrant la prise de vue")
    s.add_argument("-o", "--output", help="dossier de sortie (defaut : <dossier>_geotagues)")
    s.add_argument("--tz", type=float, help="decalage horaire de l'heure EXIF par rapport a UTC, en heures "
                                            "(defaut : EXIF OffsetTime, sinon fuseau de cet ordinateur)")
    s.add_argument("--clock-offset", type=float, default=0.0,
                   help="avance de l'horloge de l'appareil sur l'heure reelle, en secondes (defaut 0)")
    s.add_argument("--max-gap", type=float, default=30.0, help="trou maximal tolere dans la trace, en s (defaut 30)")
    s.add_argument("--overwrite-gps", action="store_true", help="recalculer aussi les images deja positionnees")
    s.set_defaults(func=cmd_geotag)

    s = sub.add_parser("filter", help="ecarter les images floues d'un dossier (a faire avant l'envoi)")
    s.add_argument("folder")
    s.add_argument("--blur-ratio", type=float, default=0.5)
    s.add_argument("--min-sharpness", type=float, default=80.0)
    s.add_argument("--window", type=int, default=7, help="voisines comparees de chaque cote (defaut 7)")
    s.add_argument("--dry-run", action="store_true", help="mesurer et ecrire sharpness.csv sans rien deplacer")
    s.set_defaults(func=cmd_filter)

    def api_opts(sp):
        sp.add_argument("--api-url", default=DEFAULT_API,
                        help="instance : %s ou une URL (defaut %s)" % (", ".join(KNOWN_INSTANCES), DEFAULT_API))
        sp.add_argument("--token", help="jeton (sinon : variable PANORAMAX_TOKEN ou connexion enregistree)")

    s = sub.add_parser("login", help="se connecter (ouvre le navigateur)")
    api_opts(s)
    s.set_defaults(func=cmd_login)
    s = sub.add_parser("logout", help="oublier le jeton local")
    api_opts(s)
    s.set_defaults(func=cmd_logout)
    s = sub.add_parser("whoami", help="verifier la connexion")
    api_opts(s)
    s.set_defaults(func=cmd_whoami)

    s = sub.add_parser("upload", help="envoyer un dossier d'images sur Panoramax")
    s.add_argument("folder")
    api_opts(s)
    s.add_argument("--title")
    s.add_argument("--visibility", choices=["anyone", "logged-only", "owner-only"])
    s.add_argument("--semantic", action="append", default=[], metavar="CLE=VALEUR")
    s.add_argument("--wait", action="store_true", help="attendre la fin du traitement serveur")
    s.add_argument("--yes", action="store_true", help="ne pas demander de confirmation")
    s.set_defaults(func=cmd_upload)

    s = sub.add_parser("status", help="etat d'un lot envoye")
    s.add_argument("upload_set_id")
    api_opts(s)
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("list", help="lister vos envois (serveur + journal local)")
    api_opts(s)
    s.add_argument("--limit", type=int, default=100, help="nombre maximum de lots (1-100)")
    s.add_argument("--history", action="store_true", help="inclure aussi les lots supprimes du journal local")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("show", help="detail d'un lot et actions possibles")
    s.add_argument("upload_set_id")
    api_opts(s)
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("visibility", help="changer la visibilite d'un lot")
    s.add_argument("upload_set_id")
    s.add_argument("visibility", choices=VISIBILITIES)
    api_opts(s)
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_visibility)

    s = sub.add_parser("delete", help="supprimer un lot (images et sequences comprises)")
    s.add_argument("upload_set_id")
    api_opts(s)
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_delete)

    s = sub.add_parser("delete-sequence", help="supprimer une sequence")
    s.add_argument("collection_id")
    api_opts(s)
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_delete_sequence)
    return p


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    return args.func(args)
