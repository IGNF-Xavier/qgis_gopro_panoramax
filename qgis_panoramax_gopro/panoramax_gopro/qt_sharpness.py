"""Mesure de nettete sans Pillow : QImage (Qt, fourni par QGIS) + numpy (fourni par QGIS).

Meme definition que `core/sharpness.py` (variance d'un Laplacien sur la luminance reduite a 960 px,
bas de l'image ignore) : les seuils de l'outil en ligne de commande s'appliquent tels quels.
"""
from __future__ import annotations

from qgis.PyQt.QtGui import QImage, QImageReader

from .core.sharpness import DEFAULT_CROP_BOTTOM, REDUCED_WIDTH, reduction_factor


def available() -> bool:
    try:
        import numpy  # noqa: F401
    except ImportError:
        return False
    return True


def qt_sharpness_of_file(path: str, crop_bottom: float = DEFAULT_CROP_BOTTOM, width: int = REDUCED_WIDTH) -> float:
    import numpy as np

    reader = QImageReader(path)
    reader.setAutoTransform(False)
    img = reader.read()
    if img.isNull():
        raise OSError("image illisible : %s (%s)" % (path, reader.errorString()))
    img = img.convertToFormat(QImage.Format_Grayscale8)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    ptr = img.constBits()
    ptr.setsize(h * bpl)
    arr = np.frombuffer(ptr, dtype=np.uint8).reshape(h, bpl)[:, :w]
    f = reduction_factor(w, width)
    if f > 1:  # moyenne par blocs, comme Pillow Image.reduce
        hh, ww = (h // f) * f, (w // f) * f
        arr = np.rint(arr[:hh, :ww].reshape(hh // f, f, ww // f, f).astype(np.float32).mean(axis=(1, 3)))
    a = arr[:max(8, int(arr.shape[0] * (1.0 - crop_bottom)))].astype(np.float32)
    lap = (a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:] - 4.0 * a[1:-1, 1:-1]) / 4.0 + 128.0
    lap = np.clip(np.rint(lap), 0, 255)
    return float(lap.var()) * 16.0
