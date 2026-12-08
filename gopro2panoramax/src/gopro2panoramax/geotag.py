"""Geotaguer des images prises autrement (appareil photo, telephone...) a partir d'une trace GPX.

Chaque image est rapprochee de la trace par son heure de prise de vue (EXIF DateTimeOriginal).
Les originaux ne sont JAMAIS modifies : le resultat est ecrit dans un autre dossier, sans
recompression des images (seul le segment EXIF est remplace). Necessite Pillow (lecture/ecriture EXIF).
"""
from __future__ import annotations

import bisect
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional, Tuple

from .track import FramePlan, GpsPoint, heading_at, interpolate_at, load_gpx

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass
class ImageInfo:
    path: str
    taken: Optional[datetime] = None  # heure locale telle qu'ecrite dans l'EXIF (naive)
    offset_min: Optional[int] = None  # OffsetTimeOriginal, si l'appareil l'ecrit
    has_gps: bool = False


@dataclass
class GeotagResult:
    total: int = 0
    tagged: List[Tuple[FramePlan, str]] = field(default_factory=list)
    already_gps: List[str] = field(default_factory=list)  # copiees telles quelles
    no_time: List[str] = field(default_factory=list)
    outside_track: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


def read_image_info(path: str) -> ImageInfo:
    from PIL import Image

    info = ImageInfo(path)
    with Image.open(path) as im:
        ex = im.getexif()
        sub = ex.get_ifd(0x8769)
        raw = sub.get(0x9003) or ex.get(0x0132)
        if raw:
            try:
                info.taken = datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S")
                ss = str(sub.get(0x9291) or "").strip()
                if ss.isdigit():
                    info.taken += timedelta(seconds=float("0." + ss))
            except ValueError:
                pass
        off = sub.get(0x9011)
        if off:
            try:
                sign = -1 if str(off).strip().startswith("-") else 1
                hh, mm = str(off).strip().lstrip("+-").split(":")
                info.offset_min = sign * (int(hh) * 60 + int(mm))
            except ValueError:
                pass
        gps = ex.get_ifd(0x8825)
        info.has_gps = bool(gps.get(2) and gps.get(4))
    return info


def image_utc(info: ImageInfo, tz_hours: Optional[float], clock_offset_s: float) -> Optional[datetime]:
    """Heure UTC de prise de vue. Priorite : fuseau donne par l'utilisateur, puis EXIF, puis fuseau de cette machine."""
    if info.taken is None:
        return None
    if tz_hours is not None:
        local = info.taken.replace(tzinfo=timezone(timedelta(hours=tz_hours)))
    elif info.offset_min is not None:
        local = info.taken.replace(tzinfo=timezone(timedelta(minutes=info.offset_min)))
    else:
        local = info.taken.astimezone()  # naive -> fuseau de la machine (heure d'ete comprise)
    return local.astimezone(timezone.utc) - timedelta(seconds=clock_offset_s)


def load_track(gpx_path: str) -> List[GpsPoint]:
    """Trace GPX en temps absolu : t = secondes depuis 1970 (UTC)."""
    return load_gpx(gpx_path, EPOCH)


def geotag_folder(
    src: str,
    dst: str,
    points: List[GpsPoint],
    tz_hours: Optional[float] = None,
    clock_offset_s: float = 0.0,
    overwrite_gps: bool = False,
    max_gap_s: float = 30.0,
    make: str = "",
    progress: Callable[[int, int], None] = lambda d, t: None,
    should_cancel: Callable[[], bool] = lambda: False,
) -> GeotagResult:
    from PIL import Image

    from .exif import add_gps, splice_exif
    from .service import Cancelled, jpeg_files

    if os.path.abspath(src) == os.path.abspath(dst):
        raise ValueError("Le dossier de sortie doit etre different du dossier source (les originaux ne sont pas modifies).")
    files = jpeg_files(src)
    res = GeotagResult(total=len(files))
    os.makedirs(dst, exist_ok=True)
    times = [p.t for p in points]
    first_t0 = None
    for n, path in enumerate(files, 1):
        if should_cancel():
            raise Cancelled("Geotaguage interrompu.")
        name = os.path.basename(path)
        out = os.path.join(dst, name)
        info = read_image_info(path)
        progress(n, len(files))
        if info.has_gps and not overwrite_gps:
            shutil.copy2(path, out)
            res.already_gps.append(name)
            continue
        utc = image_utc(info, tz_hours, clock_offset_s)
        if utc is None:
            res.no_time.append(name)
            continue
        t = (utc - EPOCH).total_seconds()
        pt = interpolate_at(points, t)
        k = bisect.bisect_right(times, t)
        if pt is None or (0 < k < len(points) and points[k].t - points[k - 1].t > max_gap_s):
            res.outside_track.append(name)
            continue
        pt.utc = utc
        nearest = min(range(max(0, k - 1), min(len(points), k + 1)), key=lambda i: abs(points[i].t - t))
        heading = heading_at(points, nearest)
        with Image.open(path) as im:
            ex = im.getexif()
            if make and not ex.get(0x010F):
                ex[0x010F] = make
            add_gps(ex, pt, heading)
            exif_bytes = ex.tobytes()
        splice_exif(path, out, exif_bytes)
        if first_t0 is None:
            first_t0 = t
        res.tagged.append((FramePlan(t=t - first_t0, point=pt, heading=heading), out))
    if res.tagged:
        res.notes.append("premiere image geotaguee : %s UTC" % res.tagged[0][0].point.utc.strftime("%Y-%m-%d %H:%M:%S"))
    if points:
        res.notes.append("trace GPX : de %s a %s (UTC)" % (points[0].utc.strftime("%Y-%m-%d %H:%M:%S"),
                                                         points[-1].utc.strftime("%Y-%m-%d %H:%M:%S")))
    return res
