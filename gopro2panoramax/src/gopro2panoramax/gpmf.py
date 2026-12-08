"""Lecture de la telemetrie GoPro (GPMF) dans un fichier MP4.

Python pur, sans dependance : utilisable depuis le plugin QGIS.
Gere GPS9 (HERO11 et suivantes) et GPS5 (HERO5 a HERO10).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import BinaryIO, Dict, Iterator, List, Optional, Tuple

from .track import GpsPoint

TYPE_FMT = {
    "l": ">i", "L": ">I", "s": ">h", "S": ">H", "b": ">b", "B": ">B",
    "f": ">f", "d": ">d", "j": ">q", "J": ">Q",
}
_INFO_KEYS = {
    "STNM", "SCAL", "TYPE", "UNIT", "SIUN", "TSMP", "STMP", "EMPT", "TICK", "TOCK",
    "ORIN", "ORIO", "MTRX", "GPSF", "GPSU", "GPSP", "GPSA", "TIMO", "TIME",
}


class TelemetryError(Exception):
    """La video n'a pas de telemetrie GoPro exploitable."""


@dataclass
class Telemetry:
    device: str = ""
    duration: float = 0.0
    streams: List[str] = field(default_factory=list)
    gps: List[GpsPoint] = field(default_factory=list)

    @property
    def has_gps_stream(self) -> bool:
        return "GPS9" in self.streams or "GPS5" in self.streams


# ---------------------------------------------------------------- MP4 -------

def _boxes(f: BinaryIO, start: int, end: int) -> Iterator[Tuple[str, int, int]]:
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        size, typ = struct.unpack(">I4s", f.read(8))
        hsize = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            hsize = 16
        elif size == 0:
            size = end - pos
        if size < hsize:
            return
        yield typ.decode("latin1"), pos + hsize, pos + size
        pos += size


def _child(f: BinaryIO, span: Tuple[int, int], name: str) -> Optional[Tuple[int, int]]:
    for typ, s, e in _boxes(f, *span):
        if typ == name:
            return s, e
    return None


def _gpmd_track(f: BinaryIO):
    f.seek(0, 2)
    fsize = f.tell()
    moov = None
    for typ, s, e in _boxes(f, 0, fsize):
        if typ == "moov":
            moov = (s, e)
            break
    if not moov:
        raise TelemetryError("Fichier MP4 invalide (pas de bloc moov).")
    for typ, s, e in _boxes(f, *moov):
        if typ != "trak":
            continue
        mdia = _child(f, (s, e), "mdia")
        minf = _child(f, mdia, "minf") if mdia else None
        stbl = _child(f, minf, "stbl") if minf else None
        stsd = _child(f, stbl, "stsd") if stbl else None
        if not stsd:
            continue
        f.seek(stsd[0] + 12)
        if f.read(4) != b"gpmd":
            continue
        mdhd = _child(f, mdia, "mdhd")
        f.seek(mdhd[0])
        version = f.read(1)[0]
        f.seek(mdhd[0] + (20 if version == 1 else 12))
        timescale = struct.unpack(">I", f.read(4))[0]
        return stbl, timescale
    raise TelemetryError(
        "Aucune piste de telemetrie GoPro (gpmd) : fichier re-encode ou export Quik ? "
        "Utilisez le fichier d'origine de la camera."
    )


def _sample_layout(f: BinaryIO, stbl: Tuple[int, int]):
    b = _child(f, stbl, "stsz")
    f.seek(b[0] + 4)
    fixed, count = struct.unpack(">II", f.read(8))
    sizes = [fixed] * count if fixed else list(struct.unpack(">%dI" % count, f.read(4 * count)))
    b = _child(f, stbl, "stco")
    if b:
        f.seek(b[0] + 4)
        n = struct.unpack(">I", f.read(4))[0]
        chunks = list(struct.unpack(">%dI" % n, f.read(4 * n)))
    else:
        b = _child(f, stbl, "co64")
        f.seek(b[0] + 4)
        n = struct.unpack(">I", f.read(4))[0]
        chunks = list(struct.unpack(">%dQ" % n, f.read(8 * n)))
    b = _child(f, stbl, "stsc")
    f.seek(b[0] + 4)
    n = struct.unpack(">I", f.read(4))[0]
    stsc = [struct.unpack(">III", f.read(12)) for _ in range(n)]
    b = _child(f, stbl, "stts")
    f.seek(b[0] + 4)
    n = struct.unpack(">I", f.read(4))[0]
    durations: List[int] = []
    for _ in range(n):
        cnt, d = struct.unpack(">II", f.read(8))
        durations += [d] * cnt
    offsets: List[int] = []
    idx = 0
    for ci, off in enumerate(chunks):
        per = 0
        for first, spc, _ in stsc:
            if first <= ci + 1:
                per = spc
        pos = off
        for _ in range(per):
            if idx >= len(sizes):
                break
            offsets.append(pos)
            pos += sizes[idx]
            idx += 1
    return offsets, sizes, durations


# --------------------------------------------------------------- GPMF -------

def _parse_klv(buf: bytes, streams: List[dict], ctx: Optional[dict] = None) -> dict:
    ctx = ctx if ctx is not None else {}
    pos = 0
    while pos + 8 <= len(buf):
        key = buf[pos:pos + 4].decode("latin1")
        typ = chr(buf[pos + 4]) if buf[pos + 4] else "\0"
        size = buf[pos + 5]
        rep = struct.unpack(">H", buf[pos + 6:pos + 8])[0]
        length = size * rep
        data = buf[pos + 8:pos + 8 + length]
        pos += 8 + ((length + 3) & ~3)
        if typ == "\0":
            sub: dict = {}
            _parse_klv(data, streams, sub)
            if key == "STRM":
                streams.append(sub)
            continue
        ctx.setdefault(key, []).append((typ, size, rep, data))
    return ctx


def _device_name(payload: bytes) -> str:
    i = payload.find(b"DVNM")
    if i < 0 or i + 8 > len(payload):
        return ""
    size = payload[i + 5]
    rep = struct.unpack(">H", payload[i + 6:i + 8])[0]
    return payload[i + 8:i + 8 + size * rep].decode("latin1").strip("\0 ")


def _scales(strm: dict, nfields: int) -> List[float]:
    if "SCAL" not in strm:
        return [1.0] * nfields
    t, sz, rep, d = strm["SCAL"][0]
    fmt = TYPE_FMT[t]
    n = sz * rep // struct.calcsize(fmt)
    vals = list(struct.unpack(">%d%s" % (n, fmt[1]), d))
    if len(vals) == 1:
        vals = vals * nfields
    return [float(v) or 1.0 for v in vals]


def _decode_record(types: str, data: bytes) -> List[float]:
    out, p = [], 0
    for t in types:
        fmt = TYPE_FMT[t]
        n = struct.calcsize(fmt)
        out.append(struct.unpack(fmt, data[p:p + n])[0])
        p += n
    return out


def gps_from_stream(strm: dict) -> List[dict]:
    """Echantillons GPS (sans temps video) d'un flux GPS9 ou GPS5."""
    rows: List[dict] = []
    if "GPS9" in strm:
        _, sz, rep, d = strm["GPS9"][0]
        types = strm["TYPE"][0][3].decode().rstrip("\0") if "TYPE" in strm else "lllllllSS"
        scal = _scales(strm, len(types))
        for i in range(rep):
            raw = _decode_record(types, d[i * sz:(i + 1) * sz])
            v = [x / scal[j] for j, x in enumerate(raw)]
            utc = datetime(2000, 1, 1, tzinfo=timezone.utc) + timedelta(days=v[5], seconds=v[6])
            rows.append(dict(lat=v[0], lon=v[1], alt=v[2], speed=v[3], utc=utc, dop=v[7], fix=int(round(v[8]))))
    elif "GPS5" in strm:
        _, sz, rep, d = strm["GPS5"][0]
        scal = _scales(strm, 5)
        fix = struct.unpack(">I", strm["GPSF"][0][3][:4])[0] if "GPSF" in strm else 3
        dop = struct.unpack(">H", strm["GPSP"][0][3][:2])[0] / 100 if "GPSP" in strm else None
        base = None
        if "GPSU" in strm:
            s = strm["GPSU"][0][3].decode("ascii", "ignore").strip("\0")
            try:
                base = datetime.strptime(s[:12], "%y%m%d%H%M%S").replace(tzinfo=timezone.utc) + timedelta(
                    seconds=float("0" + s[12:])
                )
            except ValueError:
                base = None
        if base is not None:
            for i in range(rep):
                raw = struct.unpack(">5i", d[i * sz:(i + 1) * sz])
                v = [x / scal[j] for j, x in enumerate(raw)]
                rows.append(dict(lat=v[0], lon=v[1], alt=v[2], speed=v[3],
                                 utc=base + timedelta(seconds=i / max(rep, 1)), dop=dop, fix=fix))
    return rows


def read_telemetry(path: str) -> Telemetry:
    """Lit la telemetrie d'une video GoPro. Leve TelemetryError si absente."""
    tel = Telemetry()
    names = set()
    with open(path, "rb") as f:
        stbl, timescale = _gpmd_track(f)
        offsets, sizes, durations = _sample_layout(f, stbl)
        t0 = 0.0
        for off, size, dur in zip(offsets, sizes, durations):
            f.seek(off)
            payload = f.read(size)
            if not tel.device:
                tel.device = _device_name(payload)
            streams: List[dict] = []
            _parse_klv(payload, streams)
            span = dur / timescale
            # La HERO11 ecrit GPS5 ET GPS9 (memes mesures) : on garde GPS9, plus riche.
            has_gps9 = any("GPS9" in s for s in streams)
            for strm in streams:
                for k in strm:
                    if k not in _INFO_KEYS:
                        names.add(k)
                if has_gps9 and "GPS5" in strm and "GPS9" not in strm:
                    continue
                rows = gps_from_stream(strm)
                for i, r in enumerate(rows):
                    tel.gps.append(GpsPoint(t=t0 + i / len(rows) * span, utc=r["utc"], lat=r["lat"],
                                            lon=r["lon"], alt=r["alt"], speed=r["speed"], dop=r["dop"], fix=r["fix"]))
            t0 += span
        tel.duration = t0
    tel.streams = sorted(names)
    return tel
