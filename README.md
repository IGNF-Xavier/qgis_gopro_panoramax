# Panoramax GoPro

Extension QGIS et outil en ligne de commande pour passer **d'une vidéo GoPro à des images publiées sur
[Panoramax](https://panoramax.fr)** : lecture du GPS, extraction d'images géolocalisées, tri des images floues,
envoi, puis suivi de ses envois sur la carte.

> **Version expérimentale (0.1.0), projet personnel non officiel.** Voir [ce qui a été testé](#état-des-tests)
> avant de publier des images : commencez par un petit lot en visibilité « moi seul ».

![Onglet Configuration de l'assistant](docs/images/configuration.png)

## Fonctionnalités

| Étape | Ce que fait l'outil |
|---|---|
| Vidéo | lit la télémétrie GPS de la GoPro, bascule sur une trace GPX (téléphone) si le GPS caméra est mauvais, extrait une image tous les N mètres |
| Images | écarte les images floues (déplacées, jamais supprimées) ; positionne avec un GPX des images prises autrement |
| Envoi | connexion par le navigateur, envoi par l'API avec reprise, licence et visibilité affichées avant envoi |
| Suivi | liste des envois, changement de visibilité, suppression, affichage des séquences sur la carte |

Dans QGIS, tout est disponible de deux façons :

- un **assistant guidé** (icône dans la barre d'outils) ;
- un **fournisseur Processing « Panoramax GoPro »** (10 algorithmes) utilisable dans la boîte à outils, le modeleur
  graphique, le traitement par lots et `qgis_process`.

## Installation rapide

1. Télécharger `panoramax_gopro.zip` depuis la page [Releases](https://github.com/IGNF-Xavier/qgis_gopro_panoramax/releases).
2. Dans QGIS : *Extensions > Installer/Gérer les extensions > Installer depuis un ZIP*.
3. Activer « Panoramax GoPro » (cocher au besoin « Afficher aussi les extensions expérimentales »).
4. Pour extraire des images d'une vidéo, installer en plus l'outil externe (une fois, Python 3.10 ou plus) :

```
python -m pip install "gopro2panoramax[extract] @ https://github.com/IGNF-Xavier/qgis_gopro_panoramax/releases/download/v0.1.0/gopro2panoramax-0.1.0-py3-none-any.whl"
```

L'onglet *Configuration* de l'assistant vérifie cette installation étape par étape.

## Documentation

- [Guide utilisateur](docs/guide-utilisateur.md) : de l'installation à la publication, GPS de la HERO11, dépannage
- [Algorithmes Processing](docs/algorithmes.md) : paramètres et sorties
- [Ligne de commande](docs/ligne-de-commande.md) : l'outil `gopro2panoramax`
- [Développement](docs/developpement.md) : architecture, construction, tests
- [Journal des modifications](CHANGELOG.md)

## État des tests

| Élément | Vérification |
|---|---|
| Cœur et ligne de commande | tests automatisés |
| Connexion, envoi, liste, suppression (ligne de commande) | essayés sur panoramax.ign.fr |
| Changement de visibilité | testé sur un faux serveur uniquement |
| Extension QGIS | tests automatisés dans QGIS 3.44 (Windows) contre un faux serveur local ; aucun envoi réel depuis l'extension |
| Algorithmes « Se connecter » et « Charger une séquence » | non couverts par les tests |
| Extraction vidéo | HERO11 Black, trace GPX de secours. La lecture d'un GPS caméra valide n'est testée qu'avec des données synthétiques |
| Linux, macOS, QGIS Qt6 | non testés |

Les vidéos 360° (`.360`, GoPro MAX) ne sont pas prises en charge.

## Vie privée

Les images envoyées sont publiées sous la licence de l'instance (Licence Ouverte Etalab 2.0 pour l'instance IGN,
CC-BY-SA 4.0 pour OpenStreetMap France). Le floutage des visages et des plaques est fait par le serveur. Vérifiez vos
images avant de les rendre publiques, en particulier au départ et à l'arrivée de vos trajets.

## Licence

[GNU GPL version 2 ou ultérieure](LICENSE).
