"""Extraction des images d'une video vers des JPEG geotagues. Necessite PyAV et Pillow."""
from __future__ import annotations

import os
from typing import Callable, List, Optional, Tuple

from .exif import build_exif
from .track import FramePlan


def video_info(path: str) -> dict:
    import av

    with av.open(path) as c:
        s = c.streams.video[0]
        return {
            "width": s.codec_context.width,
            "height": s.codec_context.height,
            "fps": float(s.average_rate) if s.average_rate else None,
            "codec": s.codec_context.name,
            "duration": float(c.duration / 1_000_000) if c.duration else None,
        }


def extract_frames(
    video_path: str,
    plans: List[FramePlan],
    out_dir: str,
    prefix: str = "img_",
    start_index: int = 1,
    quality: int = 92,
    make: str = "GoPro",
    model: str = "",
    heading_offset: float = 0.0,
    progress: Optional[Callable[[int, int], None]] = None,
) -> List[Tuple[FramePlan, str]]:
    """Ecrit un JPEG par plan. Retourne les couples (plan, chemin) effectivement ecrits."""
    import av

    os.makedirs(out_dir, exist_ok=True)
    written: List[Tuple[FramePlan, str]] = []
    if not plans:
        return written
    with av.open(video_path) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        tb = float(stream.time_base)
        base = (stream.start_time or 0) * tb
        pos = None  # temps du dernier frame decode
        frames = None
        for n, plan in enumerate(plans):
            target = plan.t
            # On ne cherche (seek) que si le prochain instant est loin du curseur courant.
            if frames is None or pos is None or target - pos > 2.0 or target < pos:
                container.seek(int((target + base) / tb), stream=stream, backward=True, any_frame=False)
                frames = container.decode(stream)
                pos = None
            image = None
            for frame in frames:
                ft = frame.pts * tb - base if frame.pts is not None else None
                if ft is None:
                    continue
                pos = ft
                if ft >= target - 1e-3:
                    image = frame.to_image()
                    break
            if image is None:
                continue
            heading = plan.heading
            if heading is not None:
                heading = (heading + heading_offset) % 360.0
            exif = build_exif(plan.point, heading, make=make, model=model)
            name = os.path.join(out_dir, "%s%06d.jpg" % (prefix, start_index + len(written)))
            image.save(name, "JPEG", quality=quality, exif=exif.tobytes())
            written.append((plan, name))
            if progress:
                progress(n + 1, len(plans))
    return written
