"""Fabrique un faux MP4 GoPro contenant uniquement une piste de telemetrie GPMF (pour les tests)."""
import struct
from datetime import datetime, timezone


def klv(key: bytes, typ: bytes, size: int, rep: int, data: bytes) -> bytes:
    pad = (-len(data)) % 4
    return key + typ + bytes([size]) + struct.pack(">H", rep) + data + b"\0" * pad


def container(key: bytes, inner: bytes) -> bytes:
    return klv(key, b"\0", 1, len(inner), inner)


def gps5_stream(rows):
    """Flux GPS5 (anciens modeles, ou double ecriture sur HERO11). rows : (lat, lon, alt, speed)."""
    data = b"".join(struct.pack(">5i", round(lat * 1e7), round(lon * 1e7), round(alt * 1000), round(sp * 1000),
                                round(sp * 100)) for lat, lon, alt, sp in rows)
    g = klv(b"STNM", b"c", 1, 8, b"GPS (Lat")
    g += klv(b"SCAL", b"l", 4, 5, struct.pack(">5i", 10000000, 10000000, 1000, 1000, 100))
    g += klv(b"GPSF", b"L", 4, 1, struct.pack(">I", 3))
    g += klv(b"GPSP", b"S", 2, 1, struct.pack(">H", 120))
    g += klv(b"GPSU", b"U", 16, 1, b"261202091500.000")
    g += klv(b"GPS5", b"l", 20, len(rows), data)
    return container(b"STRM", g)


def gps9_payload(rows, with_gps=True, device="HERO11 Black", extra=b""):
    """rows : liste de (lat, lon, alt, speed2d, days, secs, dop, fix)."""
    other =container(b"STRM", klv(b"STNM", b"c", 1, 4, b"ACCL") + klv(b"ACCL", b"s", 6, 1, struct.pack(">3h", 1, 2, 3)))
    inner = klv(b"DVNM", b"c", len(device), 1, device.encode())
    inner += other
    if with_gps:
        scal = struct.pack(">9i", 10000000, 10000000, 1000, 1000, 100, 1, 1000, 100, 1)
        data = b""
        for lat, lon, alt, sp, days, secs, dop, fix in rows:
            data += struct.pack(">7i2H", round(lat * 1e7), round(lon * 1e7), round(alt * 1000), round(sp * 1000),
                                round(sp * 100), days, round(secs * 1000), round(dop * 100), fix)
        g = klv(b"STNM", b"c", 1, 8, b"GPS (Lat")
        g += klv(b"SCAL", b"l", 4, 9, scal)
        g += klv(b"TYPE", b"c", 1, 9, b"lllllllSS")
        g += klv(b"GPS9", b"?", 32, len(rows), data)
        inner += container(b"STRM", g)
    inner += extra
    return container(b"DEVC", inner)


def box(typ: bytes, content: bytes) -> bytes:
    return struct.pack(">I", 8 + len(content)) + typ + content


def make_mp4(path, payloads, timescale=1000, sample_dur=1000):
    ftyp = box(b"ftyp", b"mp41\0\0\0\0mp41")
    mdat_content = b"".join(payloads)
    mdat = box(b"mdat", mdat_content)
    first = len(ftyp) + 8
    offsets, pos = [], first
    for p in payloads:
        offsets.append(pos)
        pos += len(p)
    vf = b"\0\0\0\0"
    stsd = box(b"stsd", vf + struct.pack(">I", 1) + box(b"gpmd", b"\0" * 8))
    stsz = box(b"stsz", vf + struct.pack(">II", 0, len(payloads)) + b"".join(struct.pack(">I", len(p)) for p in payloads))
    stco = box(b"stco", vf + struct.pack(">I", 1) + struct.pack(">I", offsets[0]))
    stsc = box(b"stsc", vf + struct.pack(">I", 1) + struct.pack(">III", 1, len(payloads), 1))
    stts = box(b"stts", vf + struct.pack(">I", 1) + struct.pack(">II", len(payloads), sample_dur))
    stbl = box(b"stbl", stsd + stsz + stco + stsc + stts)
    mdhd = box(b"mdhd", vf + struct.pack(">IIII", 0, 0, timescale, sample_dur * len(payloads)) + b"\0" * 4)
    moov = box(b"moov", box(b"trak", box(b"mdia", mdhd + box(b"minf", stbl))))
    with open(path, "wb") as f:
        f.write(ftyp + mdat + moov)


def days_secs(dt: datetime):
    d0 = datetime(2000, 1, 1, tzinfo=timezone.utc)
    delta = dt - d0
    return delta.days, delta.seconds + delta.microseconds / 1e6
