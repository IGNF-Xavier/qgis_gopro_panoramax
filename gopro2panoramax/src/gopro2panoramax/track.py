"""Trace GPS : filtrage, echantillonnage par distance, cap.

Module en Python pur (bibliotheque standard), utilisable dans QGIS.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Optional

EARTH_RADIUS_M = 6371008.8


@dataclass
class GpsPoint:
    """Un echantillon GPS. `t` = secondes depuis le debut de la video."""

    t: float
    utc: datetime
    lat: float
    lon: float
    alt: float = 0.0
    speed: Optional[float] = None  # m/s, vitesse 2D
    dop: Optional[float] = None
    fix: Optional[int] = None  # 0 = aucun, 2 = 2D, 3 = 3D


@dataclass
class FramePlan:
    """Une image a extraire : instant dans la video, position et cap."""

    t: float
    point: GpsPoint
    heading: Optional[float]


def haversine_m(a: GpsPoint, b: GpsPoint) -> float:
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dphi = p2 - p1
    dlmb = math.radians(b.lon - a.lon)
    h = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def bearing_deg(a: GpsPoint, b: GpsPoint) -> float:
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dlmb = math.radians(b.lon - a.lon)
    y = math.sin(dlmb) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dlmb)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def filter_points(
    points: Iterable[GpsPoint],
    max_dop: float = 5.0,
    max_speed_ms: float = 70.0,
    require_fix: bool = True,
) -> List[GpsPoint]:
    """Ecarte les points sans fix, mal conditionnes ou aberrants (sauts)."""
    kept: List[GpsPoint] = []
    for p in points:
        if require_fix and p.fix is not None and p.fix < 2:
            continue
        if p.dop is not None and p.dop > max_dop:
            continue
        if abs(p.lat) < 1e-9 and abs(p.lon) < 1e-9:
            continue
        if kept:
            dt = p.t - kept[-1].t
            if dt <= 0:
                continue
            if haversine_m(kept[-1], p) / dt > max_speed_ms:
                continue
        kept.append(p)
    return kept


def diagnose_gps(raw: List[GpsPoint], kept: List[GpsPoint], max_dop: float = 5.0) -> Optional[str]:
    """Explique pourquoi la trace est inutilisable (None si elle est exploitable)."""
    if kept:
        return None
    if not raw:
        return "Aucun echantillon GPS dans la video."
    no_fix = sum(1 for p in raw if p.fix is not None and p.fix < 2)
    bad_dop = sum(1 for p in raw if p.dop is not None and p.dop > max_dop)
    with_coords = sum(1 for p in raw if abs(p.lat) > 1e-6 or abs(p.lon) > 1e-6)
    parts = ["La camera a enregistre le GPS mais n'a jamais obtenu de position valide :"]
    parts.append("  - %.0f %% des points sans fix (fix = 0)" % (100 * no_fix / len(raw)))
    parts.append("  - %.0f %% des points avec une precision insuffisante (DOP > %g)" % (100 * bad_dop / len(raw), max_dop))
    parts.append("  - seulement %.0f %% des points portent des coordonnees, et elles ne sont pas fiables" % (100 * with_coords / len(raw)))
    parts.append("Cause probable : enregistrement lance avant l'acquisition GPS (sans position au depart, la camera")
    parts.append("n'en enregistre pas de toute la video). A faire : allumer la camera dehors avec le bouton lateral")
    parts.append("(pas QuikCapture), attendre l'icone GPS allumee (30 s a 2 min, a l'arret), antenne dessus degagee.")
    return "\n".join(parts)


def _speed(points: List[GpsPoint], i: int) -> float:
    p = points[i]
    if p.speed is not None:
        return p.speed
    # Vitesse lissee sur ~3 s : evite de prendre le bruit GPS (arret) pour un deplacement.
    lo = hi = i
    while lo > 0 and p.t - points[lo].t < 1.5:
        lo -= 1
    while hi < len(points) - 1 and points[hi].t - p.t < 1.5:
        hi += 1
    dt = points[hi].t - points[lo].t
    return haversine_m(points[lo], points[hi]) / dt if dt > 0 else 0.0


def heading_at(points: List[GpsPoint], i: int, baseline_m: float = 6.0) -> Optional[float]:
    """Cap de deplacement autour du point i (baseline d'au moins `baseline_m`)."""
    lo = hi = i
    while lo > 0 and haversine_m(points[lo], points[i]) < baseline_m / 2:
        lo -= 1
    while hi < len(points) - 1 and haversine_m(points[i], points[hi]) < baseline_m / 2:
        hi += 1
    if lo == hi or haversine_m(points[lo], points[hi]) < 1.0:
        return None
    return bearing_deg(points[lo], points[hi])


def select_frames(
    points: List[GpsPoint],
    every_m: float = 5.0,
    min_speed: float = 0.5,
    max_gap_s: Optional[float] = None,
) -> List[FramePlan]:
    """Choisit un point tous les `every_m` metres parcourus.

    Les moments d'arret (vitesse < `min_speed`) n'avancent pas la distance, ce qui
    evite les rafales d'images quand on est immobile. `max_gap_s` force une image
    si on n'en a pas pris depuis trop longtemps (optionnel).
    """
    plans: List[FramePlan] = []
    if not points:
        return plans
    since = 0.0
    last_t = None
    for i, p in enumerate(points):
        take = False
        by_distance = False
        if i == 0:
            take = _speed(points, 0) >= min_speed or len(points) == 1
        else:
            if _speed(points, i) >= min_speed:
                since += haversine_m(points[i - 1], p)
            if since >= every_m:
                take = by_distance = True
            elif max_gap_s and last_t is not None and p.t - last_t >= max_gap_s and _speed(points, i) >= min_speed:
                take = True
        if take:
            plans.append(FramePlan(t=p.t, point=p, heading=heading_at(points, i)))
            # on garde le reste de distance pour que l'espacement moyen reste exact
            since = min(since - every_m, every_m) if by_distance else 0.0
            last_t = p.t
    return plans


def interpolate_at(points: List[GpsPoint], t: float) -> Optional[GpsPoint]:
    """Position interpolee a l'instant `t` (None hors de la trace)."""
    if not points or t < points[0].t or t > points[-1].t:
        return None
    lo, hi = 0, len(points) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if points[mid].t <= t:
            lo = mid
        else:
            hi = mid
    a, b = points[lo], points[hi]
    if b.t == a.t:
        return a
    f = (t - a.t) / (b.t - a.t)
    return GpsPoint(
        t=t,
        utc=a.utc + (b.utc - a.utc) * f,
        lat=a.lat + (b.lat - a.lat) * f,
        lon=a.lon + (b.lon - a.lon) * f,
        alt=a.alt + (b.alt - a.alt) * f,
        speed=a.speed,
        dop=max(a.dop or 0, b.dop or 0) or None,
        fix=min(a.fix, b.fix) if a.fix is not None and b.fix is not None else None,
    )


def shift_time(points: List[GpsPoint], offset_s: float) -> List[GpsPoint]:
    """Decale la trace par rapport a la video (latence GPS, horloge)."""
    if not offset_s:
        return points
    return [
        GpsPoint(p.t + offset_s, p.utc + timedelta(seconds=offset_s), p.lat, p.lon, p.alt, p.speed, p.dop, p.fix)
        for p in points
    ]


def estimate_video_start(points: List[GpsPoint]) -> Optional[datetime]:
    """Heure UTC du debut de la video, deduite de l'horloge de la camera.

    Meme sans position valide, la camera horodate ses echantillons GPS avec son horloge.
    On prend la mediane de (heure - temps video) en ecartant les valeurs aberrantes
    (la camera ecrit parfois une date par defaut au tout debut). Precision : ~1 a 2 s.
    """
    import statistics

    cands = [p.utc.timestamp() - p.t for p in points]
    if not cands:
        return None
    med = statistics.median(cands)
    good = [c for c in cands if abs(c - med) < 60.0]
    if len(good) < max(3, len(cands) // 10):
        return None
    return datetime.fromtimestamp(statistics.median(good), tz=timezone.utc)


def densify(points: List[GpsPoint], max_step_s: float = 0.5, max_gap_s: float = 5.0) -> List[GpsPoint]:
    """Insere des points interpoles (traces 1 Hz, ex. telephone) pour un espacement precis.

    Les trous de plus de `max_gap_s` ne sont pas combles : on ne devine pas le chemin.
    """
    if not points:
        return []
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        gap = b.t - a.t
        if max_step_s < gap <= max_gap_s:
            n = int(math.ceil(gap / max_step_s))
            for k in range(1, n):
                f = k / n
                out.append(GpsPoint(t=a.t + gap * f, utc=a.utc + (b.utc - a.utc) * f,
                                    lat=a.lat + (b.lat - a.lat) * f, lon=a.lon + (b.lon - a.lon) * f,
                                    alt=a.alt + (b.alt - a.alt) * f, speed=None, dop=a.dop, fix=a.fix))
        out.append(b)
    return out


def clip_window(points: List[GpsPoint], t_min: float, t_max: float) -> List[GpsPoint]:
    """Ne garde que les points tombant dans la video."""
    return [p for p in points if t_min <= p.t <= t_max]


def load_gpx(path: str, video_start_utc: datetime) -> List[GpsPoint]:
    """Charge une trace GPX (ex. telephone) et la cale sur le debut de la video."""
    if video_start_utc.tzinfo is None:
        video_start_utc = video_start_utc.replace(tzinfo=timezone.utc)
    root = ET.parse(path).getroot()
    pts: List[GpsPoint] = []
    for el in root.iter():
        if not el.tag.endswith("}trkpt") and el.tag != "trkpt":
            continue
        t_el = ele = None
        for child in el:
            tag = child.tag.split("}")[-1]
            if tag == "time":
                t_el = child.text
            elif tag == "ele":
                ele = child.text
        if not t_el:
            continue
        utc = datetime.fromisoformat(t_el.strip().replace("Z", "+00:00"))
        if utc.tzinfo is None:
            utc = utc.replace(tzinfo=timezone.utc)
        pts.append(
            GpsPoint(
                t=(utc - video_start_utc).total_seconds(),
                utc=utc,
                lat=float(el.attrib["lat"]),
                lon=float(el.attrib["lon"]),
                alt=float(ele) if ele else 0.0,
                fix=3,
            )
        )
    pts.sort(key=lambda p: p.t)
    return pts
