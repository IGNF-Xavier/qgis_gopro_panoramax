"""Sorties GeoJSON / manifeste (a charger dans QGIS)."""
from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

from .track import FramePlan, GpsPoint


def track_geojson(points: Sequence[GpsPoint], name: str = "trace") -> dict:
    return {
        "type": "FeatureCollection",
        "name": name,
        "features": [{
            "type": "Feature",
            "properties": {"points": len(points)},
            "geometry": {"type": "LineString", "coordinates": [[p.lon, p.lat, p.alt] for p in points]},
        }],
    }


def frames_geojson(items: Sequence[Tuple[FramePlan, str]], name: str = "images") -> dict:
    import os

    feats = []
    for plan, path in items:
        p = plan.point
        feats.append({
            "type": "Feature",
            "properties": {
                "file": os.path.basename(path),
                "t_video_s": round(plan.t, 3),
                "utc": p.utc.isoformat(),
                "heading": None if plan.heading is None else round(plan.heading, 1),
                "speed_ms": None if p.speed is None else round(p.speed, 2),
                "dop": p.dop,
            },
            "geometry": {"type": "Point", "coordinates": [p.lon, p.lat, p.alt]},
        })
    return {"type": "FeatureCollection", "name": name, "features": feats}


def quality_summary(raw: Sequence[GpsPoint], kept: Sequence[GpsPoint]) -> dict:
    from .track import haversine_m

    length = sum(haversine_m(a, b) for a, b in zip(kept, kept[1:]))
    return {
        "samples": len(raw),
        "kept": len(kept),
        "kept_pct": round(100 * len(kept) / len(raw), 1) if raw else 0.0,
        "length_m": round(length, 1),
        "start_utc": kept[0].utc.isoformat() if kept else None,
        "end_utc": kept[-1].utc.isoformat() if kept else None,
    }
