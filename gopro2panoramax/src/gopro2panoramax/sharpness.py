"""Mesure de nettete des images et detection du flou. Necessite Pillow (pas numpy).

Score = variance d'un Laplacien sur la luminance, calculee sur une image reduite (largeur
fixe) et privee de sa partie basse, ou se trouvent le plus souvent le guidon ou le capot :
ces elements rigides sont nets meme quand la scene est floue et fausseraient la mesure.
Les scores n'ont de sens que comparés entre eux (memes parametres) : unite arbitraire.
"""
from __future__ import annotations

import statistics
from typing import List, Optional, Sequence

REDUCED_WIDTH = 960
DEFAULT_CROP_BOTTOM = 0.35


def _lap_kernel():
    from PIL import ImageFilter

    # scale=4 garde les contours forts dans la plage 0-255 (offset 128) sans ecretage
    return ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=4, offset=128)


def sharpness_gray(gray, crop_bottom: float = DEFAULT_CROP_BOTTOM) -> float:
    """Score d'une image deja en niveaux de gris ('L') et deja reduite."""
    from PIL import ImageStat

    w, h = gray.size
    keep = max(8, int(h * (1.0 - crop_bottom)))
    g = gray.crop((0, 0, w, keep))
    # Pillow ne filtre pas le pourtour d'1 pixel (il le recopie tel quel) : on l'exclut, sinon il domine le score.
    f = g.filter(_lap_kernel()).crop((1, 1, w - 1, keep - 1))
    return float(ImageStat.Stat(f).var[0]) * 16.0


def reduction_factor(width: int, target: int = REDUCED_WIDTH) -> int:
    """Facteur entier de reduction (moyenne par blocs) pour ramener la largeur pres de `target`."""
    return max(1, int(round(width / float(target))))


def sharpness(img, crop_bottom: float = DEFAULT_CROP_BOTTOM, width: int = REDUCED_WIDTH) -> float:
    """Score d'une image PIL quelconque (convertie et reduite ici par moyenne de blocs entiers :
    meme operation que la version QImage/numpy du plugin QGIS, donc memes scores)."""
    g = img.convert("L")
    f = reduction_factor(g.width, width)
    if f > 1:
        g = g.reduce(f)
    return sharpness_gray(g, crop_bottom)


def sharpness_of_file(path: str, crop_bottom: float = DEFAULT_CROP_BOTTOM) -> float:
    from PIL import Image

    with Image.open(path) as im:
        return sharpness(im, crop_bottom)


def local_medians(scores: Sequence[float], window: int = 7) -> List[float]:
    """Mediane glissante des scores voisins (±window), l'image elle-meme exclue."""
    out = []
    n = len(scores)
    for i in range(n):
        neigh = [scores[j] for j in range(max(0, i - window), min(n, i + window + 1)) if j != i]
        out.append(statistics.median(neigh) if neigh else scores[i])
    return out


def classify(
    scores: Sequence[float],
    min_score: float = 0.0,
    ratio: float = 0.5,
    window: int = 7,
) -> List[Optional[str]]:
    """Pour chaque image : None si on la garde, sinon la raison du rejet.

    - `min_score` : seuil absolu (images globalement floues ou trop sombres) ;
    - `ratio`     : rejet si le score tombe sous `ratio` x la mediane des voisines
                    (a-coup, cahot, freinage : flou ponctuel au milieu d'images correctes).
    """
    meds = local_medians(scores, window)
    reasons: List[Optional[str]] = []
    for s, m in zip(scores, meds):
        if s < min_score:
            reasons.append("sous le seuil absolu (%.0f < %.0f)" % (s, min_score))
        elif ratio > 0 and m > 0 and s < ratio * m:
            reasons.append("plus floue que ses voisines (%.0f < %.0f %% de %.0f)" % (s, ratio * 100, m))
        else:
            reasons.append(None)
    return reasons
