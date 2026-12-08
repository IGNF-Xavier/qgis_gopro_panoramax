# gopro2panoramax

Videos GoPro (HERO5 a HERO11+) -> images JPEG geotaguees -> envoi sur Panoramax.

Etat : **v0.1.0, coeur + ligne de commande**. Teste sur un faux serveur local et sur une
video reelle avec une trace GPX fictive. **Jamais teste sur un vrai serveur Panoramax** ni avec
une video contenant un vrai GPS de camera (la lecture GPS9 est validee sur des donnees de test
fabriquees selon la specification GPMF).

## Architecture

| Module | Role | Dependances |
|---|---|---|
| `gpmf.py` | lit la telemetrie GPS (GPS9 / GPS5) dans le MP4 | aucune |
| `track.py` | filtrage, echantillonnage par distance, cap, GPX | aucune |
| `panoramax_api.py` | client de l'API (transport injectable) | aucune |
| `auth.py` | connexion par navigateur, stockage du jeton injectable | aucune |
| `export.py` | GeoJSON pour QGIS | aucune |
| `exif.py`, `frames.py` | extraction des images + EXIF | PyAV, Pillow |
| `cli.py` | ligne de commande | - |

Tout ce qui est en "aucune" peut etre embarque dans un plugin QGIS (Python pur, pas de binaire).
Le plugin fournira son transport (`QgsBlockingNetworkRequest`) et son `TokenStore`
(`QgsAuthManager`, comme le plugin Geoplateforme).

## Utilisation

Depuis le dossier `src` (ou apres `pip install .[extract]`) :

```
python -m gopro2panoramax inspect GX010001.MP4
python -m gopro2panoramax extract GX010001.MP4 GX020001.MP4 -o images --every 5
python -m gopro2panoramax login --api-url ign
python -m gopro2panoramax upload images --api-url ign --wait
python -m gopro2panoramax status <id du lot> --api-url ign
```

- `inspect` : verifie le GPS (et dit pourquoi il manque). `--geojson trace.geojson` pour QGIS.
- `extract` : une image tous les N metres (`--every`), arrets ignores (`--min-speed`),
  decalage GPS/video (`--offset-ms`), `--dry-run` pour planifier sans extraire.
  GPS camera par defaut ; si moins de 80 % de points valides, repli sur `--gpx trace.gpx`
  (ex. telephone), calee sur l'horloge de la camera (ou `--start 2026-12-02T09:15:00Z`).
  `--gps-source camera|gpx|auto` pour forcer. Ecrit aussi `track.geojson` et `images.geojson` (couches QGIS).
  Les images floues sont ecartees automatiquement (voir `filter`), sauf `--no-blur-filter`.
- `geotag <dossier> --gpx trace.gpx` : positionne des images prises autrement (appareil photo, telephone) par leur
  heure de prise de vue ; ecrit des copies dans `<dossier>_geotagues` (originaux intacts, images non recompressees).
  `--tz` (fuseau de l'heure EXIF, defaut : OffsetTime EXIF puis fuseau de l'ordinateur), `--clock-offset` (avance de
  l'horloge de l'appareil, en s), `--max-gap` (trou de trace tolere). Les images deja positionnees sont recopiees telles quelles.
- `filter <dossier>` : mesure la nettete (variance du Laplacien, bas de l'image ignore : guidon/capot),
  ecrit `sharpness.csv` et deplace dans `_flous/` les images plus floues que leurs voisines
  (`--blur-ratio 0.5`) ou sous un seuil absolu (`--min-sharpness 80`). `--dry-run` pour simuler.
  Reperes mesures (variance du Laplacien, unite arbitraire) : jour net ~1150 (mediane, 90 % au-dessus de 700), memes images
  avec un flou fort ~25, video de nuit testee ~68 (la plupart des images ecartees au seuil de 80).
  Le seuil absolu depend de la scene (ciel uni, route lisse) : ajustez `--min-sharpness` au besoin ;
  `sharpness.csv` donne le score de chaque image.
- `login` : ouvre le navigateur, le jeton est enregistre (`%APPDATA%\gopro2panoramax`).
  Variante : `--token <jeton>`. Aussi : variable d'environnement `PANORAMAX_TOKEN`.
- `upload` : affiche l'instance et sa licence, demande confirmation (`--yes` pour passer),
  reprend un envoi interrompu en relancant la meme commande.

### Gerer ses envois

```
python -m gopro2panoramax list --api-url ign              # tous vos lots : serveur + journal local
python -m gopro2panoramax show <id du lot> --api-url ign  # detail, images refusees, actions possibles
python -m gopro2panoramax visibility <id> owner-only --api-url ign
python -m gopro2panoramax delete <id> --api-url ign       # lot + images + sequences (irreversible)
python -m gopro2panoramax delete-sequence <id sequence> --api-url ign
```

- `list` croise la liste du serveur (tous les lots, y compris ceux deja traites) et le journal local
  `%APPDATA%\gopro2panoramax\uploads.json` (dossier source, etat). `--json` pour un usage scripte,
  `--history` pour inclure les lots supprimes.
- `delete` et `delete-sequence` demandent confirmation (`--yes` pour passer). Apres une suppression,
  le dossier source peut etre renvoye : l'outil cree alors un nouveau lot.
- `visibility ... anyone` demande confirmation (publication) ; restreindre ne demande rien.
- **Premier essai recommande** : `upload <dossier> --visibility owner-only` sur un lot court (30 a 50
  images), verification sur le site, puis `visibility ... anyone` ou `delete`.

Instances connues : `ign` (Etalab 2.0), `osm-fr` (CC-BY-SA 4.0), ou n'importe quelle URL.

## Tests

```
set PYTHONPATH=src
python -m unittest discover -s tests
```

## Avoir un GPS fiable sur la HERO11

1. **Pas de QuikCapture** : allumer avec le bouton lateral (Mode/Alimentation), sinon la camera filme avant d'avoir capte les satellites.
2. **Attendre l'icone GPS allumee** avant de filmer (balayer l'ecran arriere vers le bas ; 30 s a 2 min, dehors).
   Si la video demarre sans position verrouillee, aucune donnee GPS n'est enregistree pour tout le clip, meme si le signal
   arrive ensuite (cas observe : horloge presente, aucune position).
3. **Antenne degagee** : elle est sur le dessus, pres du bouton d'enregistrement ; pas de camera a l'envers, de boitier
   metallique ni de Media Mod si la precision compte.
4. **Rester immobile** pendant l'acquisition : beaucoup plus rapide qu'en mouvement.

En cas d'echec, la trace GPX du telephone sert de secours (`--gpx`).

## Limites connues

- Utiliser le fichier **original** de la camera (un export Quik peut perdre la telemetrie).
- Les videos `.360` (MAX / MAX 2) ne sont pas gerees (conversion equirectangulaire a part).
- Le decalage entre GPS et image (latence) se regle a la main avec `--offset-ms`.
- Le cap est calcule depuis la direction de deplacement (camera supposee orientee vers l'avant).
- Chaque video est echantillonnee independamment : au raccord de deux fichiers d'une meme prise,
  l'espacement des images peut etre irregulier une fois.
- Routes d'envoi, de liste, de suppression et de modification lues dans la specification OpenAPI
  v2.17 de panoramax.ign.fr ; a revalider sur chaque instance (`/api/docs/swagger`).
- Liste des lots : la specification ne donne pas de filtre "tout" en exemple. L'outil essaie
  `completed = TRUE OR completed = FALSE`, puis un filtre vide si le serveur refuse. Non verifie
  sur un vrai serveur.
- Changer la visibilite modifie le lot puis chacune de ses sequences ; le comportement exact cote
  serveur (propagation, re-traitement) n'est pas verifie.
- Le journal local ne connait que les envois faits avec cet outil ; `list` montre les autres via le serveur.
