# Développement

## Architecture

```
gopro2panoramax/src (Python pur)  ->  algorithmes Processing  ->  assistant / boîte à outils / modeleur / qgis_process
                                  ->  ligne de commande
```

| Chemin | Contenu |
|---|---|
| `gopro2panoramax/src/gopro2panoramax/` | cœur : télémétrie GPMF, trace, netteté, géopositionnement, client API, opérations partagées (`service.py`) ; `cli.py` et `frames.py` (PyAV) pour la ligne de commande |
| `qgis_panoramax_gopro/panoramax_gopro/algorithms.py`, `provider.py` | fournisseur Processing : adaptation du cœur à QGIS |
| `.../dialog.py` | assistant : lance les algorithmes (`QgsProcessingAlgRunnerTask`) |
| `.../qgis_io.py` | transport HTTP (`QgsNetworkAccessManager`) et jeton (`QgsAuthManager`) |
| `.../qt_sharpness.py` | netteté avec `QImage` et numpy, mêmes scores que la version Pillow |
| `.../external.py` | détection et lancement de l'outil d'extraction |

L'extension ne contient aucun binaire. Son dossier `core/` est une copie du cœur, générée et non versionnée.

## Construire

```
python sync_core.py        # copie le cœur dans l'extension (sans cli.py ni frames.py)
python build_plugin.py     # panoramax_gopro.zip
python -m pip wheel --no-deps -w dist ./gopro2panoramax
```

## Tester

Cœur et ligne de commande (depuis `gopro2panoramax/`, avec `src` dans `PYTHONPATH`, `av` et `Pillow` installés) :

```
python -m unittest discover -s tests
```

Extension, avec le Python de QGIS, contre un faux serveur local, après `python sync_core.py` :

```
"C:\Program Files\QGIS 3.44\bin\python-qgis-ltr.bat" qgis_panoramax_gopro\tests\qgis_smoke.py
```

Variables facultatives pour les essais sur des données réelles : `PANO_TEST_VIDEO`, `PANO_TEST_GPX`,
`PANO_TEST_IMAGES`. L'extraction réelle demande l'outil installé dans le Python du système.

## Publier une version

Aligner la version dans `gopro2panoramax/pyproject.toml`, `src/gopro2panoramax/__init__.py` et `metadata.txt`, mettre à
jour `CHANGELOG.md`, puis joindre à la release `panoramax_gopro.zip` et la roue `gopro2panoramax-<version>-py3-none-any.whl`
(l'extension construit l'adresse d'installation à partir de sa version).
