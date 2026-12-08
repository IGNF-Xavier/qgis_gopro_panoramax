"""Algorithmes Processing du fournisseur « Panoramax GoPro ».

Toute la logique metier est dans `core/` (Python pur) ; ces algorithmes ne font que l'adapter a QGIS :
parametres, avancement, annulation, couches de sortie. Ils sont donc utilisables dans la boite a outils,
le modeleur graphique, le traitement par lots et `qgis_process`. L'assistant du plugin les lance lui aussi.
"""
from __future__ import annotations

import json
import os
import time
from typing import Dict, List, Optional

from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsFeature, QgsFeatureSink, QgsField, QgsFields,
                       QgsGeometry, QgsPointXY, QgsProcessing, QgsProcessingAlgorithm, QgsProcessingException,
                       QgsProcessingParameterBoolean, QgsProcessingParameterDefinition, QgsProcessingParameterEnum, QgsProcessingParameterFeatureSink,
                       QgsProcessingParameterFile, QgsProcessingParameterFolderDestination,
                       QgsProcessingParameterMultipleLayers, QgsProcessingParameterNumber,
                       QgsProcessingParameterString, QgsProcessingOutputNumber, QgsProcessingOutputString,
                       QgsProcessingOutputFolder, QgsWkbTypes, QgsSettings)
from qgis.PyQt.QtCore import QVariant

from . import external, qt_sharpness
from .core import service
from .core.auth import login
from .core.export import frames_geojson, quality_summary, track_geojson
from .core.history import UploadHistory
from .core.panoramax_api import ApiError, PanoramaxClient, licence_for, normalize_url
from .qgis_io import QgisTokenStore, QgisTransport, history_path

VISIBILITIES = [None, "owner-only", "logged-only", "anyone"]
VISIBILITY_LABELS = ["Par defaut (compte / instance)", "Moi seul (owner-only)",
                     "Utilisateurs connectes (logged-only)", "Tout le monde (anyone)"]
WGS84 = "EPSG:4326"


# ---------------------------------------------------------------- outils communs --

def _field_type(value):
    if isinstance(value, bool):
        return QVariant.Bool
    if isinstance(value, int):
        return QVariant.LongLong
    if isinstance(value, float):
        return QVariant.Double
    return QVariant.String


def rows_from_geojson(data: dict) -> List[tuple]:
    """FeatureCollection -> [(proprietes scalaires, QgsGeometry|None)]."""
    rows = []
    for feat in (data or {}).get("features", []):
        props = {}
        for k, v in (feat.get("properties") or {}).items():
            props[k] = v if isinstance(v, (str, int, float, bool)) or v is None else json.dumps(v, ensure_ascii=False)
        if feat.get("id") is not None:
            props.setdefault("id", str(feat["id"]))
        g = feat.get("geometry")
        geom = None
        if g and g.get("type") == "Point":
            geom = QgsGeometry.fromPointXY(QgsPointXY(g["coordinates"][0], g["coordinates"][1]))
        elif g and g.get("type") == "LineString":
            geom = QgsGeometry.fromPolylineXY([QgsPointXY(c[0], c[1]) for c in g["coordinates"]])
        rows.append((props, geom))
    return rows


class PanoramaxAlgorithm(QgsProcessingAlgorithm):
    """Base : metadonnees communes, client authentifie, sorties vectorielles."""

    GROUP = ("compte", "0. Compte")
    NAME = ""
    TITLE = ""
    HELP = ""
    NEEDS_TOKEN = False

    def name(self):
        return self.NAME

    def displayName(self):
        return self.TITLE

    def group(self):
        return self.GROUP[1]

    def groupId(self):
        return self.GROUP[0]

    def shortHelpString(self):
        return self.HELP

    def tags(self):
        return ["panoramax", "gopro", "photo360", "street-level"]

    def createInstance(self):
        return type(self)()

    # -- parametres communs
    def add_instance_params(self):
        self.addParameter(QgsProcessingParameterString(
            "INSTANCE", "Instance Panoramax (ign, osm-fr ou URL)",
            defaultValue=QgsSettings().value("panoramax_gopro/instance", "ign")))
        p = QgsProcessingParameterString("TOKEN", "Jeton (sinon : celui enregistre dans QGIS)", optional=True)
        p.setFlags(p.flags() | QgsProcessingParameterDefinition.FlagAdvanced)
        self.addParameter(p)

    def prepareAlgorithm(self, parameters, context, feedback):
        # Thread principal : c'est ici que le mot de passe maitre de QGIS peut etre demande.
        if self.NEEDS_TOKEN and not self.parameterAsString(parameters, "TOKEN", context):
            am = QgsApplication.authManager()
            if not am.masterPasswordIsSet() and not am.setMasterPassword(True):
                feedback.reportError("Mot de passe maitre QGIS non saisi : impossible de lire le jeton enregistre.", True)
                return False
        return True

    def client(self, parameters, context, need_token=True) -> PanoramaxClient:
        url = normalize_url(self.parameterAsString(parameters, "INSTANCE", context))
        client = PanoramaxClient(url, transport=QgisTransport())
        client.token = self.parameterAsString(parameters, "TOKEN", context) or QgisTokenStore().load(url)
        if need_token and not client.token:
            raise QgsProcessingException(
                "Non connecte a %s : lancez d'abord « Se connecter a Panoramax » (ou fournissez un jeton)." % url)
        return client

    def history(self) -> UploadHistory:
        return UploadHistory(history_path())

    # -- sorties vectorielles
    def add_sink(self, name, description, geometry_type, optional=True):
        self.addParameter(QgsProcessingParameterFeatureSink(name, description, geometry_type, optional=optional,
                                                            createByDefault=not optional))

    def fill_sink(self, parameters, context, name, geometry_type, rows) -> Dict[str, str]:
        """Remplit la sortie `name` si elle est demandee. Les champs sont deduits des proprietes."""
        if name not in parameters or parameters[name] is None:
            return {}
        keys: Dict[str, int] = {}
        for props, _ in rows:
            for k, v in props.items():
                kind = _field_type(v) if v is not None else None
                if k not in keys:
                    keys[k] = kind or QVariant.String
                elif kind is not None and kind != keys[k]:
                    keys[k] = QVariant.Double if {keys[k], kind} == {QVariant.LongLong, QVariant.Double} else QVariant.String
        fields = QgsFields()
        for k, t in keys.items():
            fields.append(QgsField(k, t))
        sink, dest = self.parameterAsSink(parameters, name, context, fields, geometry_type,
                                          QgsCoordinateReferenceSystem(WGS84))
        if sink is None:
            return {}
        for props, geom in rows:
            f = QgsFeature(fields)
            if geom is not None:
                f.setGeometry(geom)
            f.setAttributes([props.get(k) for k in keys])
            sink.addFeature(f, QgsFeatureSink.FastInsert)
        return {name: dest}


def _folder(self, parameters, context, name="FOLDER"):
    path = self.parameterAsString(parameters, name, context)
    if not path or not os.path.isdir(path):
        raise QgsProcessingException("Dossier introuvable : %s" % path)
    return path


# ----------------------------------------------------------------------- compte --

class LoginAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "login", "Se connecter a Panoramax", ("compte", "0. Compte")
    HELP = ("Ouvre le navigateur pour valider la connexion a l'instance, puis range le jeton dans le gestionnaire "
            "d'authentification de QGIS (chiffre par le mot de passe maitre). A faire une fois par instance.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterString(
            "INSTANCE", "Instance Panoramax (ign, osm-fr ou URL)", defaultValue=QgsSettings().value("panoramax_gopro/instance", "ign")))
        self.addOutput(QgsProcessingOutputString("USER", "Utilisateur connecte"))

    def prepareAlgorithm(self, parameters, context, feedback):
        am = QgsApplication.authManager()
        if not am.masterPasswordIsSet() and not am.setMasterPassword(True):
            feedback.reportError("Mot de passe maitre QGIS requis pour enregistrer le jeton.", True)
            return False
        return True

    def processAlgorithm(self, parameters, context, feedback):
        import webbrowser

        client = self.client(parameters, context, need_token=False)

        class Mem:
            token = None

            def save(self, api_url, token, token_id="", user=""):
                self.token = token

        mem = Mem()

        def sleep(seconds):
            if feedback.isCanceled():
                raise QgsProcessingException("Connexion annulee.")
            time.sleep(seconds)

        def open_browser(url):
            feedback.pushInfo("Validez la connexion dans le navigateur : %s" % url)
            webbrowser.open(url)

        try:
            user = login(client, mem, open_browser, sleep=sleep)
        except Exception as e:
            raise QgsProcessingException("Echec de la connexion : %s" % e)
        QgisTokenStore().save(client.base_url, mem.token, user=user.get("name", ""))
        QgsSettings().setValue("panoramax_gopro/instance", self.parameterAsString(parameters, "INSTANCE", context))
        feedback.pushInfo("Connecte en tant que %s." % user.get("name", "?"))
        return {"USER": user.get("name", "")}


# ------------------------------------------------------------------------ video --

class InspectVideoAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "inspect_video", "Verifier le GPS d'une video", ("video", "1. Video")
    HELP = ("Lit la telemetrie GPS d'une video GoPro (aucun outil externe necessaire) et produit la trace. "
            "Si le GPS de la camera est inutilisable, une trace GPX (telephone) peut le remplacer : elle est calee sur "
            "l'horloge de la camera.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile("VIDEO", "Video GoPro", extension="mp4"))
        self.addParameter(QgsProcessingParameterFile("GPX", "Trace GPX de secours", extension="gpx", optional=True))
        self.addParameter(QgsProcessingParameterNumber("OFFSET_MS", "Decalage trace/video (ms)",
                                                       QgsProcessingParameterNumber.Double, 0.0))
        self.add_sink("TRACK", "Trace GPS", QgsProcessing.TypeVectorLine, optional=False)
        self.addOutput(QgsProcessingOutputString("REPORT", "Compte rendu"))
        self.addOutput(QgsProcessingOutputNumber("DISTANCE_M", "Distance (m)"))

    def processAlgorithm(self, parameters, context, feedback):
        video = self.parameterAsString(parameters, "VIDEO", context)
        gpx = self.parameterAsString(parameters, "GPX", context) or None
        try:
            r = service.resolve_track(video, gpx=gpx, offset_ms=self.parameterAsDouble(parameters, "OFFSET_MS", context))
        except service.TrackError as e:
            raise QgsProcessingException(str(e))
        q = quality_summary(r.raw, r.points)
        lines = ["%s  [%s, trace %s]" % (os.path.basename(video), r.device or "?", r.source)]
        lines += ["  - " + n for n in r.notes]
        lines.append("  echantillons : %d, utilisables : %d, distance : %.0f m" % (q["samples"], q["kept"], q["length_m"]))
        report = "\n".join(lines)
        feedback.pushInfo(report)
        out = self.fill_sink(parameters, context, "TRACK", QgsWkbTypes.LineString,
                             rows_from_geojson(track_geojson(r.points, os.path.basename(video))))
        out.update({"REPORT": report, "DISTANCE_M": q["length_m"]})
        return out


class ExtractVideoAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "extract_video", "Extraire des images d'une video", ("video", "1. Video")
    HELP = ("Extrait une image geolocalisee tous les N metres le long du trajet (GPS de la camera, ou trace GPX de "
            "secours), puis ecarte les images floues. Le decodage video est confie a l'outil externe "
            "<i>gopro2panoramax</i> (a installer une fois : voir l'onglet Configuration de l'assistant) ; il tourne en "
            "arriere-plan et l'avancement est suivi ici.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterMultipleLayers("VIDEOS", "Video(s) GoPro", QgsProcessing.TypeFile))
        self.addParameter(QgsProcessingParameterFile("GPX", "Trace GPX de secours", extension="gpx", optional=True))
        self.addParameter(QgsProcessingParameterNumber("EVERY", "Une image tous les (m)",
                                                       QgsProcessingParameterNumber.Double, 5.0, minValue=1.0))
        self.addParameter(QgsProcessingParameterNumber("OFFSET_MS", "Decalage trace/video (ms)",
                                                       QgsProcessingParameterNumber.Double, 0.0))
        self.addParameter(QgsProcessingParameterBoolean("BLUR_FILTER", "Ecarter les images floues", True))
        self.addParameter(QgsProcessingParameterString(
            "PYTHON", "Python de l'outil (vide = detection automatique)", optional=True))
        self.addParameter(QgsProcessingParameterFolderDestination("OUTPUT_FOLDER", "Dossier des images"))
        self.add_sink("IMAGES", "Images (points)", QgsProcessing.TypeVectorPoint)
        self.addOutput(QgsProcessingOutputNumber("COUNT", "Nombre d'images"))

    def processAlgorithm(self, parameters, context, feedback):
        videos = self.parameterAsFileList(parameters, "VIDEOS", context)
        if not videos:
            raise QgsProcessingException("Aucune video choisie.")
        out = self.parameterAsString(parameters, "OUTPUT_FOLDER", context)
        diag = external.diagnose(self.parameterAsString(parameters, "PYTHON", context))
        if not diag["ready"]:
            raise QgsProcessingException(
                "L'outil d'extraction n'est pas installe (gopro2panoramax[extract] dans un Python 3.10+). "
                "Voir l'onglet Configuration de l'assistant Panoramax GoPro.")
        args = ["extract"] + list(videos) + ["-o", out, "--every", "%g" % self.parameterAsDouble(parameters, "EVERY", context)]
        gpx = self.parameterAsString(parameters, "GPX", context)
        if gpx:
            args += ["--gpx", gpx]
        off = self.parameterAsDouble(parameters, "OFFSET_MS", context)
        if off:
            args += ["--offset-ms", "%g" % off]
        if not self.parameterAsBool(parameters, "BLUR_FILTER", context):
            args.append("--no-blur-filter")
        code, tail = external.run_blocking(
            diag["cmd"], args, on_line=feedback.pushInfo,
            on_progress=lambda d, n: feedback.setProgress(100.0 * d / n if n else 0),
            should_cancel=feedback.isCanceled)
        if code is None:
            raise QgsProcessingException("Extraction annulee.")
        if code != 0:
            raise QgsProcessingException("L'outil d'extraction a echoue (code %s) :\n%s" % (code, "\n".join(tail)))
        rows, count = [], 0
        gj = os.path.join(out, "images.geojson")
        if os.path.exists(gj):
            with open(gj, encoding="utf-8") as f:
                data = json.load(f)
            rows = rows_from_geojson(data)
            count = len(rows)
        res = self.fill_sink(parameters, context, "IMAGES", QgsWkbTypes.Point, rows)
        res.update({"OUTPUT_FOLDER": out, "COUNT": count})
        return res


# ----------------------------------------------------------------------- images --

class FilterBlurAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "filter_blur", "Ecarter les images floues", ("images", "2. Images")
    HELP = ("Mesure la nettete de chaque JPEG (variance du Laplacien, bas de l'image ignore) et deplace les images "
            "floues dans le sous-dossier <i>_flous</i> : une image est ecartee si son score est sous le seuil absolu "
            "ou sous la moitie de celui de ses voisines. Rien n'est supprime ; le detail est ecrit dans sharpness.csv.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile("FOLDER", "Dossier d'images", QgsProcessingParameterFile.Folder))
        self.addParameter(QgsProcessingParameterNumber("MIN_SCORE", "Seuil absolu de nettete",
                                                       QgsProcessingParameterNumber.Double, 80.0, minValue=0.0))
        self.addParameter(QgsProcessingParameterNumber("RATIO", "Ratio vs voisines (0 = desactive)",
                                                       QgsProcessingParameterNumber.Double, 0.5, minValue=0.0, maxValue=1.0))
        self.addParameter(QgsProcessingParameterBoolean("DRY_RUN", "Simulation (ne rien deplacer)", False))
        self.addOutput(QgsProcessingOutputNumber("REJECTED", "Images ecartees"))
        self.addOutput(QgsProcessingOutputNumber("TOTAL", "Images mesurees"))

    def processAlgorithm(self, parameters, context, feedback):
        folder = _folder(self, parameters, context)
        scorer = qt_sharpness.qt_sharpness_of_file if qt_sharpness.available() else None
        try:
            res = service.filter_folder(
                folder, ratio=self.parameterAsDouble(parameters, "RATIO", context),
                min_score=self.parameterAsDouble(parameters, "MIN_SCORE", context),
                apply=not self.parameterAsBool(parameters, "DRY_RUN", context),
                progress=lambda d, n: feedback.setProgress(100.0 * d / n if n else 0),
                should_cancel=feedback.isCanceled, scorer=scorer)
        except service.Cancelled:
            raise QgsProcessingException("Mesure interrompue.")
        except ImportError:
            raise QgsProcessingException("Ni numpy ni Pillow ne sont disponibles dans cette installation de QGIS.")
        bad = res["rejected"]
        feedback.pushInfo("%d images mesurees, %d jugees floues (detail : sharpness.csv)." % (res["total"], len(bad)))
        return {"REJECTED": len(bad), "TOTAL": res["total"]}


class GeotagAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "geotag", "Positionner des images avec une trace GPX", ("images", "2. Images")
    HELP = ("Pour des images prises autrement (appareil photo, telephone) : chaque image est rapprochee de la trace GPX "
            "par son heure de prise de vue. Les originaux ne sont jamais modifies : le resultat est une copie, sans "
            "recompression, dans le dossier de sortie. Les images deja positionnees sont recopiees telles quelles.")

    def initAlgorithm(self, config=None):
        from datetime import datetime

        self.addParameter(QgsProcessingParameterFile("FOLDER", "Dossier d'images", QgsProcessingParameterFile.Folder))
        self.addParameter(QgsProcessingParameterFile("GPX", "Trace GPX", extension="gpx"))
        self.addParameter(QgsProcessingParameterNumber(
            "TZ", "Fuseau de l'heure des images par rapport a UTC (h)", QgsProcessingParameterNumber.Double,
            datetime.now().astimezone().utcoffset().total_seconds() / 3600.0, minValue=-12.0, maxValue=14.0))
        self.addParameter(QgsProcessingParameterNumber(
            "CLOCK_OFFSET", "Avance de l'horloge de l'appareil (s)", QgsProcessingParameterNumber.Double, 0.0))
        self.addParameter(QgsProcessingParameterBoolean("OVERWRITE", "Recalculer aussi les images deja positionnees", False))
        self.addParameter(QgsProcessingParameterFolderDestination("OUTPUT_FOLDER", "Dossier des copies positionnees"))
        self.add_sink("IMAGES", "Images (points)", QgsProcessing.TypeVectorPoint)
        self.addOutput(QgsProcessingOutputNumber("TAGGED", "Images positionnees"))
        self.addOutput(QgsProcessingOutputNumber("OUTSIDE", "Images hors de la trace"))

    def processAlgorithm(self, parameters, context, feedback):
        try:
            from .core.geotag import geotag_folder, load_track
        except ImportError as e:
            raise QgsProcessingException(str(e))
        folder = _folder(self, parameters, context)
        out = self.parameterAsString(parameters, "OUTPUT_FOLDER", context)
        try:
            pts = load_track(self.parameterAsString(parameters, "GPX", context))
        except (OSError, ValueError) as e:
            raise QgsProcessingException("GPX illisible : %s" % e)
        if len(pts) < 2:
            raise QgsProcessingException("Le GPX contient moins de 2 points horodates.")
        try:
            res = geotag_folder(
                folder, out, pts, tz_hours=self.parameterAsDouble(parameters, "TZ", context),
                clock_offset_s=self.parameterAsDouble(parameters, "CLOCK_OFFSET", context),
                overwrite_gps=self.parameterAsBool(parameters, "OVERWRITE", context),
                progress=lambda d, n: feedback.setProgress(100.0 * d / n if n else 0), should_cancel=feedback.isCanceled)
        except service.Cancelled:
            raise QgsProcessingException("Positionnement interrompu.")
        except (ValueError, ImportError) as e:
            raise QgsProcessingException(str(e))
        for n in res.notes:
            feedback.pushInfo("  - " + n)
        feedback.pushInfo("Images : %d. Positionnees : %d, deja positionnees : %d, hors de la trace : %d, sans heure : %d."
                          % (res.total, len(res.tagged), len(res.already_gps), len(res.outside_track), len(res.no_time)))
        if res.outside_track:
            feedback.pushWarning("Hors trace (verifiez le fuseau et l'horloge) : %s" % ", ".join(res.outside_track[:5]))
        data = frames_geojson(res.tagged)
        if res.tagged:
            with open(os.path.join(out, "images.geojson"), "w", encoding="utf-8") as f:
                json.dump(data, f)
            with open(os.path.join(out, "track.geojson"), "w", encoding="utf-8") as f:
                json.dump(track_geojson(pts, "trace"), f)
        out_res = self.fill_sink(parameters, context, "IMAGES", QgsWkbTypes.Point, rows_from_geojson(data))
        out_res.update({"OUTPUT_FOLDER": out, "TAGGED": len(res.tagged), "OUTSIDE": len(res.outside_track)})
        return out_res


# ------------------------------------------------------------------------ envoi --

class UploadAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "upload", "Envoyer des images sur Panoramax", ("envoi", "3. Envoi")
    HELP = ("Envoie tous les JPEG du dossier dans un nouveau lot, puis le termine. Un envoi interrompu reprend la ou il "
            "s'etait arrete (relancer avec le meme dossier). La licence appliquee est celle de l'instance ; le flou des "
            "visages et plaques est applique par le serveur. Premier essai : visibilite « moi seul ».")
    NEEDS_TOKEN = True

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile("FOLDER", "Dossier d'images", QgsProcessingParameterFile.Folder))
        self.add_instance_params()
        self.addParameter(QgsProcessingParameterString("TITLE", "Titre de la sequence", optional=True))
        self.addParameter(QgsProcessingParameterEnum("VISIBILITY", "Visibilite", VISIBILITY_LABELS, defaultValue=1))
        self.addOutput(QgsProcessingOutputString("UPLOAD_SET", "Identifiant du lot"))

    def processAlgorithm(self, parameters, context, feedback):
        folder = _folder(self, parameters, context)
        files = service.jpeg_files(folder)
        if not files:
            raise QgsProcessingException("Aucun JPEG dans %s." % folder)
        client = self.client(parameters, context)
        vis = VISIBILITIES[self.parameterAsEnum(parameters, "VISIBILITY", context)]
        title = self.parameterAsString(parameters, "TITLE", context) or os.path.basename(os.path.normpath(folder))
        feedback.pushInfo("Instance : %s ; licence : %s ; visibilite : %s ; %d images."
                          % (client.base_url, licence_for(client.base_url) or "inconnue", vis or "defaut", len(files)))
        try:
            us_id = service.upload_folder(
                client, folder, files, title, visibility=vis, history=self.history(), log=feedback.pushInfo,
                progress=lambda d, n: feedback.setProgress(100.0 * d / n if n else 0), should_cancel=feedback.isCanceled)
        except service.Cancelled as e:
            raise QgsProcessingException(str(e))
        except ApiError as e:
            raise QgsProcessingException("Erreur API : %s (relancez pour reprendre)." % e)
        feedback.pushInfo("Envoi termine : lot %s. Suivez le traitement avec « Lister mes envois »." % us_id)
        return {"UPLOAD_SET": us_id}


# ---------------------------------------------------------------------- gestion --

class ListUploadsAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "list_uploads", "Lister mes envois", ("gestion", "4. Mes envois")
    HELP = "Liste vos lots (serveur + journal local) avec leur etat, leur visibilite et leur dossier source."
    NEEDS_TOKEN = True

    def initAlgorithm(self, config=None):
        self.add_instance_params()
        self.add_sink("OUTPUT", "Envois", QgsProcessing.TypeVector, optional=False)

    def processAlgorithm(self, parameters, context, feedback):
        client = self.client(parameters, context)
        try:
            rows = service.list_rows(client, self.history(), log=feedback.pushInfo)
        except ApiError as e:
            raise QgsProcessingException("Erreur API : %s" % e)
        table = [({"id": r["id"], "titre": r["titre"], "cree": r["cree"], "images": int(r["images"] or 0), "etat": r["etat"],
                   "visibilite": r["visibilite"], "sequences": ",".join(r["sequences"]), "dossier": r["dossier"]}, None)
                 for r in rows]
        feedback.pushInfo("%d envoi(s)." % len(table))
        return self.fill_sink(parameters, context, "OUTPUT", QgsWkbTypes.NoGeometry, table)


class SetVisibilityAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "set_visibility", "Changer la visibilite d'un envoi", ("gestion", "4. Mes envois")
    HELP = "Change la visibilite d'un lot et de ses sequences. Rendre « anyone » (public) exige de cocher la confirmation."
    NEEDS_TOKEN = True

    def initAlgorithm(self, config=None):
        self.add_instance_params()
        self.addParameter(QgsProcessingParameterString("UPLOAD_SET", "Identifiant du lot"))
        self.addParameter(QgsProcessingParameterEnum("VISIBILITY", "Nouvelle visibilite", VISIBILITY_LABELS[1:], defaultValue=0))
        self.addParameter(QgsProcessingParameterBoolean("CONFIRM", "Je confirme la publication (si « Tout le monde »)", False))

    def processAlgorithm(self, parameters, context, feedback):
        client = self.client(parameters, context)
        vis = VISIBILITIES[1 + self.parameterAsEnum(parameters, "VISIBILITY", context)]
        if vis == "anyone" and not self.parameterAsBool(parameters, "CONFIRM", context):
            raise QgsProcessingException("Rendre le lot public demande de cocher la confirmation.")
        try:
            n = service.set_visibility(client, self.parameterAsString(parameters, "UPLOAD_SET", context), vis)
        except ApiError as e:
            raise QgsProcessingException("Modification refusee : %s" % e)
        feedback.pushInfo("Visibilite : %s (lot et %d sequence(s))." % (vis, n))
        return {}


class DeleteUploadAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "delete_upload", "Supprimer un envoi", ("gestion", "4. Mes envois")
    HELP = ("Supprime un lot, ses images et ses sequences sur le serveur. IRREVERSIBLE : la case de confirmation est "
            "obligatoire. Les originaux de votre disque ne sont pas touches.")
    NEEDS_TOKEN = True

    def initAlgorithm(self, config=None):
        self.add_instance_params()
        self.addParameter(QgsProcessingParameterString("UPLOAD_SET", "Identifiant du lot"))
        self.addParameter(QgsProcessingParameterBoolean("CONFIRM", "Je confirme la suppression definitive", False))

    def processAlgorithm(self, parameters, context, feedback):
        if not self.parameterAsBool(parameters, "CONFIRM", context):
            raise QgsProcessingException("Suppression non confirmee : cochez la confirmation.")
        client = self.client(parameters, context)
        us_id = self.parameterAsString(parameters, "UPLOAD_SET", context)
        try:
            client.delete_upload_set(us_id)
        except ApiError as e:
            raise QgsProcessingException("Suppression refusee : %s" % e)
        history = self.history()
        entry = history.update(client.base_url, us_id, status="supprime")
        if entry and entry.get("folder"):
            state = os.path.join(entry["folder"], service.STATE_FILE)
            if os.path.exists(state):
                os.remove(state)
        feedback.pushInfo("Lot %s supprime." % us_id)
        return {}


class LoadSequenceAlgorithm(PanoramaxAlgorithm):
    NAME, TITLE, GROUP = "load_sequence", "Charger une sequence envoyee", ("gestion", "4. Mes envois")
    HELP = "Charge les images (points) d'une sequence Panoramax comme couche, pour comparer le resultat a votre trace."
    NEEDS_TOKEN = True

    def initAlgorithm(self, config=None):
        self.add_instance_params()
        self.addParameter(QgsProcessingParameterString("UPLOAD_SET", "Identifiant du lot (ou de la sequence)"))
        self.add_sink("OUTPUT", "Sequence", QgsProcessing.TypeVectorPoint, optional=False)

    def processAlgorithm(self, parameters, context, feedback):
        client = self.client(parameters, context)
        ident = self.parameterAsString(parameters, "UPLOAD_SET", context)
        try:
            try:
                cols = [c["id"] for c in client.get_upload_set(ident).get("associated_collections") or []] or [ident]
            except ApiError as e:
                if e.status != 404:
                    raise
                cols = [ident]  # ce n'est pas un lot : c'est une sequence
            rows = []
            for cid in cols:
                rows += rows_from_geojson(client.collection_items(cid))
        except ApiError as e:
            raise QgsProcessingException("Erreur API : %s" % e)
        feedback.pushInfo("%d images dans %d sequence(s)." % (len(rows), len(cols)))
        return self.fill_sink(parameters, context, "OUTPUT", QgsWkbTypes.Point, rows)


ALGORITHMS = [LoginAlgorithm, InspectVideoAlgorithm, ExtractVideoAlgorithm, FilterBlurAlgorithm, GeotagAlgorithm,
              UploadAlgorithm, ListUploadsAlgorithm, SetVisibilityAlgorithm, DeleteUploadAlgorithm, LoadSequenceAlgorithm]
