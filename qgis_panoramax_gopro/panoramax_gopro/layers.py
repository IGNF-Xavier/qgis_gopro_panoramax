"""Chargement des couches dans QGIS (trace, images, sequence recuperee de l'API)."""
from __future__ import annotations

import json
import os
import tempfile
from typing import List, Optional

from qgis.core import (QgsMarkerSymbol, QgsProject, QgsProperty, QgsSymbol, QgsVectorLayer)


def _add(path_or_uri: str, name: str, provider: str = "ogr", group: Optional[str] = None) -> Optional[QgsVectorLayer]:
    layer = QgsVectorLayer(path_or_uri, name, provider)
    if not layer.isValid():
        return None
    QgsProject.instance().addMapLayer(layer)
    return layer


def style_images(layer: QgsVectorLayer, angle_field: str = "heading") -> None:
    """Fleche orientee selon le cap de prise de vue."""
    symbol = QgsMarkerSymbol.createSimple({"name": "arrow", "color": "#e8710a", "outline_color": "#ffffff", "size": "4"})
    if layer.fields().indexOf(angle_field) >= 0:
        symbol.setDataDefinedAngle(QgsProperty.fromField(angle_field))
    layer.renderer().setSymbol(symbol)
    layer.triggerRepaint()


def load_folder(folder: str) -> List[str]:
    """Charge track.geojson et images.geojson d'un dossier d'extraction. Retourne les noms charges."""
    loaded = []
    track = os.path.join(folder, "track.geojson")
    images = os.path.join(folder, "images.geojson")
    if os.path.exists(track):
        if _add(track, "Trace (%s)" % os.path.basename(folder)):
            loaded.append("trace")
    if os.path.exists(images):
        layer = _add(images, "Images (%s)" % os.path.basename(folder))
        if layer:
            style_images(layer)
            loaded.append("images")
    return loaded


def load_geojson_dict(data: dict, name: str) -> Optional[QgsVectorLayer]:
    """Charge un GeoJSON en memoire (ecrit dans un fichier temporaire que QGIS relit)."""
    fd, path = tempfile.mkstemp(prefix="panoramax_", suffix=".geojson")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    layer = _add(path, name)
    return layer
