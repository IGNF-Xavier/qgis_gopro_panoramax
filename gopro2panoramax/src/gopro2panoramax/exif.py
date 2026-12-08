"""Ecriture des metadonnees EXIF (position, heure, cap) dans un JPEG. Necessite Pillow."""
from __future__ import annotations

from typing import Optional

from .track import GpsPoint


def _dms(value: float):
    from PIL.TiffImagePlugin import IFDRational

    value = abs(value)
    deg = int(value)
    minutes = int((value - deg) * 60)
    seconds = (value - deg - minutes / 60) * 3600
    return (IFDRational(deg, 1), IFDRational(minutes, 1), IFDRational(round(seconds * 10000), 10000))


def add_gps(exif, point: GpsPoint, heading: Optional[float] = None) -> None:
    """Ajoute les balises GPS (position, altitude, heure UTC, cap, vitesse) a un objet Image.Exif."""
    from PIL.TiffImagePlugin import IFDRational

    utc = point.utc
    gps = exif.get_ifd(0x8825)
    gps[0] = b"\x02\x03\x00\x00"
    gps[1] = "N" if point.lat >= 0 else "S"
    gps[2] = _dms(point.lat)
    gps[3] = "E" if point.lon >= 0 else "W"
    gps[4] = _dms(point.lon)
    gps[5] = 0 if point.alt >= 0 else 1
    gps[6] = IFDRational(round(abs(point.alt) * 1000), 1000)
    gps[7] = (IFDRational(utc.hour, 1), IFDRational(utc.minute, 1),
              IFDRational(round((utc.second + utc.microsecond / 1e6) * 1000), 1000))
    gps[29] = utc.strftime("%Y:%m:%d")
    if heading is not None:
        gps[16] = "T"
        gps[17] = IFDRational(round(heading * 100), 100)
    if point.speed is not None:
        gps[12] = "K"
        gps[13] = IFDRational(round(point.speed * 3.6 * 100), 100)


def build_exif(
    point: GpsPoint,
    heading: Optional[float] = None,
    make: str = "GoPro",
    model: str = "",
):
    """Retourne un objet PIL.Image.Exif pret a etre passe a `Image.save(exif=...)`."""
    from PIL import Image

    exif = Image.Exif()
    exif[0x010F] = make
    if model:
        exif[0x0110] = model
    utc = point.utc
    ifd = exif.get_ifd(0x8769)
    ifd[0x9003] = utc.strftime("%Y:%m:%d %H:%M:%S")  # DateTimeOriginal
    ifd[0x9291] = "%03d" % (utc.microsecond // 1000)  # SubSecTimeOriginal
    ifd[0x9011] = "+00:00"  # OffsetTimeOriginal
    add_gps(exif, point, heading)
    return exif


def splice_exif(src: str, dst: str, exif_bytes: bytes) -> None:
    """Copie le JPEG `src` vers `dst` en remplacant son segment EXIF, SANS recompresser l'image."""
    import struct

    with open(src, "rb") as f:
        data = f.read()
    if data[:2] != b"\xff\xd8":
        raise ValueError("%s n'est pas un JPEG" % src)
    if not exif_bytes.startswith(b"Exif\x00\x00"):
        exif_bytes = b"Exif\x00\x00" + exif_bytes
    if len(exif_bytes) + 2 > 0xFFFF:
        raise ValueError("EXIF trop volumineux")
    out = [b"\xff\xd8", b"\xff\xe1", struct.pack(">H", len(exif_bytes) + 2), exif_bytes]
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        if marker == 0xDA:  # debut des donnees image : tout le reste est copie tel quel
            break
        size = struct.unpack(">H", data[i + 2:i + 4])[0]
        seg = data[i:i + 2 + size]
        if not (marker == 0xE1 and seg[4:10] == b"Exif\x00\x00"):
            out.append(seg)
        i += 2 + size
    out.append(data[i:])
    with open(dst, "wb") as f:
        f.write(b"".join(out))
