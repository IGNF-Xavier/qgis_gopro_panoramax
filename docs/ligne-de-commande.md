# Ligne de commande `gopro2panoramax`

Utilisable seule, sans QGIS. Installation : voir le [guide utilisateur](guide-utilisateur.md#loutil-dextraction-vidéo-seulement-si-vous-partez-dune-vidéo).

## Parcours

```
python -m gopro2panoramax inspect GX010001.MP4
python -m gopro2panoramax extract GX010001.MP4 -o images --every 5
python -m gopro2panoramax login --api-url ign
python -m gopro2panoramax upload images --api-url ign --visibility owner-only --wait
```

## Commandes

| Commande | Rôle et options principales |
|---|---|
| `inspect <vidéos>` | vérifie le GPS ; `--geojson trace.geojson` |
| `extract <vidéos> -o <dossier>` | `--every` (m), `--min-speed`, `--gpx`, `--gps-source auto\|camera\|gpx`, `--start`, `--offset-ms`, `--heading-offset`, `--no-blur-filter`, `--dry-run` |
| `filter <dossier>` | écarte les images floues ; `--min-sharpness` (80), `--blur-ratio` (0.5), `--dry-run` |
| `geotag <dossier> --gpx trace.gpx` | copies positionnées dans `<dossier>_geotagues` ; `--tz`, `--clock-offset`, `--max-gap`, `--overwrite-gps` |
| `login`, `logout`, `whoami` | connexion ; `--token` pour un jeton existant |
| `upload <dossier>` | `--title`, `--visibility`, `--semantic clé=valeur`, `--wait`, `--yes` |
| `status`, `list`, `show` | suivi des envois ; `list --json`, `list --history` |
| `visibility <lot> <valeur>` | `anyone`, `logged-only`, `owner-only` |
| `delete <lot>`, `delete-sequence <séquence>` | suppression définitive, avec confirmation |

`--api-url` vaut `ign` par défaut. Le jeton peut aussi venir de la variable d'environnement `PANORAMAX_TOKEN`.

**Stockage du jeton** : la ligne de commande l'enregistre dans un fichier de votre profil
(`%APPDATA%\gopro2panoramax\credentials.json`), non chiffré. L'extension QGIS utilise, elle, le gestionnaire
d'authentification chiffré de QGIS. `logout` supprime le fichier local ; révoquez le jeton sur le site de l'instance
si l'ordinateur est partagé.

`extract` et `geotag` écrivent `track.geojson` et `images.geojson`, directement chargeables dans un SIG.
