# Panoramax GoPro (extension QGIS, experimentale)

## Architecture

```
core/ (Python pur)  ->  algorithms.py (Processing)  ->  assistant (dialog.py) / boite a outils / modeleur / qgis_process
```

- **core/** : toute la logique metier (GPS, trace, nettete, positionnement, API Panoramax), sans dependance a QGIS.
- **Fournisseur Processing « Panoramax GoPro »** (`provider.py`, `algorithms.py`) : 10 algorithmes (connexion, verification du GPS,
  extraction video, nettete, positionnement GPX, envoi, liste, visibilite, suppression, chargement d'une sequence).
  Ils sont disponibles dans la boite a outils, le modeleur graphique, le traitement par lots et `qgis_process`
  (ex. `qgis_process run panoramax_gopro:upload --FOLDER=... --INSTANCE=ign --TOKEN=...`).
- **Assistant** (`dialog.py`) : simple interface guidee qui lance ces algorithmes en arriere-plan
  (`QgsProcessingAlgRunnerTask`) et charge leurs couches de sortie dans le projet. Aucune logique metier dedans.
- Sans interface (`qgis_process`), le jeton se fournit par le parametre avance `TOKEN`.


Parcours GoPro -> Panoramax dans QGIS, en Python pur (aucun binaire, aucune CLI embarquee) :

1. **Connexion** : navigateur ouvert pour valider ; jeton range dans le gestionnaire d'authentification de QGIS
   (configuration `APIHeader`, chiffree par le mot de passe maitre). Possibilite de coller un jeton.
2. **Video (GPS)** : verification du GPS par le plugin (telemetrie GPMF, repli GPX, trace affichee), puis **extraction des
   images en arriere-plan** par l'outil `gopro2panoramax` installe separement (QProcess : avancement, annulation, couches
   chargees a la fin). L'onglet affiche la procedure d'installation et verifie que l'outil est detecte.
3. **Images et envoi** : couches `track.geojson` / `images.geojson` (fleches selon le cap), ecartement des images floues
   (QImage + numpy fournis par QGIS : Pillow n'est pas requis), **images d'une autre source** (appareil photo, telephone) :
   dossier + trace GPX -> copies positionnees par l'heure de prise de vue (originaux intacts, fuseau et horloge reglables),
   puis envoi par l'API avec reprise, licence et visibilite affichees avant envoi.
4. **Mes envois** : liste serveur + journal local, etat, visibilite, suppression, affichage de la sequence envoyee comme couche.

## Developpement

Le coeur (`panoramax_gopro/core/`) est une copie de `gopro2panoramax/src` (sauf `cli.py`, `frames.py`) :
ne pas l'editer ici, lancer `python sync_core.py` a la racine du depot.

```
python build_plugin.py                      # produit panoramax_gopro.zip
"C:\Program Files\QGIS 3.44\bin\python-qgis-ltr.bat" tests\qgis_smoke.py   # test dans un vrai QGIS (faux serveur local)
```

Pour l'essayer : dezipper `panoramax_gopro` dans `%APPDATA%\QGIS\QGIS3\profiles\<profil>\python\plugins\`,
activer l'extension (experimentale : cocher "Afficher les extensions experimentales").

Documentation complete : [`docs/`](../docs). Licence : GPL v2 ou ulterieure ([LICENSE](../LICENSE)).
