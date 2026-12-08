# Algorithmes Processing

Fournisseur **Panoramax GoPro** (`panoramax_gopro`). Les algorithmes sont disponibles dans la boîte à outils, le
modeleur graphique, le traitement par lots et `qgis_process`. L'assistant les utilise aussi.

Paramètres communs aux algorithmes qui parlent au serveur : `INSTANCE` (`ign`, `osm-fr` ou URL) et, en paramètre avancé,
`TOKEN` (sinon : le jeton enregistré dans QGIS).

| Identifiant | Rôle | Paramètres | Sorties |
|---|---|---|---|
| `login` | se connecter (ouvre le navigateur) | `INSTANCE` | `USER` |
| `inspect_video` | vérifier le GPS d'une vidéo | `VIDEO`, `GPX`, `OFFSET_MS` | `TRACK` (ligne), `REPORT`, `DISTANCE_M` |
| `extract_video` | extraire des images (outil externe) | `VIDEOS`, `GPX`, `EVERY` (5 m), `OFFSET_MS`, `BLUR_FILTER`, `PYTHON`, `OUTPUT_FOLDER` | dossier, `IMAGES` (points), `COUNT` |
| `filter_blur` | écarter les images floues | `FOLDER`, `MIN_SCORE` (80), `RATIO` (0,5), `DRY_RUN` | `TOTAL`, `REJECTED` |
| `geotag` | positionner des images avec un GPX | `FOLDER`, `GPX`, `TZ`, `CLOCK_OFFSET`, `OVERWRITE`, `OUTPUT_FOLDER` | dossier, `IMAGES` (points), `TAGGED`, `OUTSIDE` |
| `upload` | envoyer un dossier de JPEG | `FOLDER`, `TITLE`, `VISIBILITY` (0 défaut, 1 moi seul, 2 connectés, 3 public) | `UPLOAD_SET` |
| `list_uploads` | lister ses envois | | `OUTPUT` (table) |
| `set_visibility` | changer la visibilité | `UPLOAD_SET`, `VISIBILITY` (0 moi seul, 1 connectés, 2 public), `CONFIRM` (exigé pour public) | |
| `delete_upload` | supprimer un envoi | `UPLOAD_SET`, `CONFIRM` (obligatoire) | |
| `load_sequence` | charger une séquence envoyée | `UPLOAD_SET` (lot ou séquence) | `OUTPUT` (points) |

## Exemple avec la console Python de QGIS

```python
import processing

r = processing.run("panoramax_gopro:geotag", {
    "FOLDER": "C:/photos", "GPX": "C:/photos/sortie.gpx", "TZ": 1.0, "CLOCK_OFFSET": 0.0,
    "OVERWRITE": False, "OUTPUT_FOLDER": "C:/photos_geotagues", "IMAGES": "TEMPORARY_OUTPUT",
})
print(r["TAGGED"], "images positionnées")
```

## Critère de netteté

Variance d'un Laplacien sur la luminance, image ramenée à environ 960 px de large, 35 % du bas ignorés (guidon, capot).
Une image est écartée si son score est inférieur à `MIN_SCORE`, ou inférieur à `RATIO` fois la médiane de ses voisines.
Ordres de grandeur mesurés : image de jour nette autour de 1000, image très floue autour de 25. Une scène pauvre en
détails (ciel, route lisse) a naturellement un score bas.
