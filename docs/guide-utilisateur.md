# Guide utilisateur

## 1. Installer

### L'extension QGIS

Prérequis : QGIS 3.28 ou plus.

1. Télécharger `panoramax_gopro.zip` depuis les [Releases](https://github.com/IGNF-Xavier/qgis_gopro_panoramax/releases).
2. *Extensions > Installer/Gérer les extensions > Installer depuis un ZIP*.
3. Activer « Panoramax GoPro ». L'extension étant expérimentale, cocher au besoin « Afficher aussi les extensions
   expérimentales » dans les paramètres du gestionnaire.

### L'outil d'extraction vidéo (seulement si vous partez d'une vidéo)

Une extension QGIS ne peut pas embarquer de décodeur vidéo. L'extraction est donc confiée à `gopro2panoramax`,
installé une fois dans un Python du système (pas celui de QGIS) ; l'extension le lance ensuite en arrière-plan.

1. Installer [Python 3.10 ou plus](https://www.python.org/downloads/) en cochant « Add python.exe to PATH ».
2. Dans un terminal :

```
python -m pip install "gopro2panoramax[extract] @ https://github.com/IGNF-Xavier/qgis_gopro_panoramax/releases/download/v0.1.0/gopro2panoramax-0.1.0-py3-none-any.whl"
```

3. Dans l'assistant, onglet *Configuration*, cliquer sur « Vérifier l'installation » : les trois lignes doivent être
   cochées (Python, outil, décodeur vidéo). Pour chaque ligne manquante, un bouton copie la commande à lancer.

## 2. Se connecter

Dans l'onglet *Configuration* :

1. Choisir l'instance en haut de la fenêtre (`ign`, `osm-fr` ou une adresse).
2. « Se connecter » ouvre le navigateur ; validez la connexion avec votre compte.
3. Le jeton est rangé dans le gestionnaire d'authentification de QGIS, chiffré par votre mot de passe maître.

Vous pouvez aussi coller un jeton existant.

## 3. Filmer avec une GoPro HERO11 : obtenir un GPS fiable

- Activer le GPS dans les réglages de la caméra.
- Allumer la caméra dehors avec le **bouton latéral**, pas avec QuikCapture.
- **Attendre que l'icône GPS soit allumée** avant de filmer (30 s à 2 min, à l'arrêt). Sans position au démarrage,
  la vidéo peut ne contenir aucune donnée GPS exploitable.
- Laisser l'antenne (sur le dessus) dégagée ; éviter le Media Mod si la précision compte.
- Filmer de jour : de nuit, la plupart des images sont floues.
- Par sécurité, enregistrer en parallèle une trace GPX avec votre téléphone.
- Garder le fichier original de la caméra : un export retraité (Quik...) peut perdre le GPS.

## 4. Extraire les images (onglet 1. Vidéo)

1. Choisir la ou les vidéos (`.MP4`) et le dossier de sortie.
2. Facultatif : une trace GPX de secours.
3. « Vérifier le GPS » affiche la trace sur la carte et un compte rendu, sans l'outil externe.
4. « Extraire les images » : une image tous les 5 m par défaut. L'extraction tourne en arrière-plan et peut être annulée.

Si le GPS de la caméra a moins de 80 % de points valides, la trace GPX est utilisée. Elle est calée sur l'horloge de la
caméra, avec une précision de l'ordre de 1 à 2 s : ajustez avec « Décalage trace/vidéo » (options avancées) si les
images sont décalées sur la carte.

![Onglet Vidéo](images/video.png)

## 5. Contrôler les images (onglet 2. Images)

- « Voir sur la carte » : trace et points orientés selon le cap.
- « Écarter les images floues » : les images floues vont dans le sous-dossier `_flous` ; rien n'est supprimé. Remettez
  une image dans le dossier si vous voulez l'envoyer quand même. `sharpness.csv` donne le score de chaque image.

### Images prises autrement (appareil photo, téléphone)

Si elles portent déjà leur position, choisissez simplement leur dossier. Sinon, dépliez « Images prises autrement » :

1. Indiquer la trace GPX enregistrée pendant la prise de vue.
2. Régler le fuseau de l'heure des images (France : +1 h en hiver, +2 h en été) et, si besoin, l'avance de l'horloge de
   l'appareil.
3. « Positionner les images » crée une copie dans `<dossier>_geotagues`. Les originaux ne sont pas modifiés et les
   images ne sont pas recompressées.

Astuce : photographiez l'heure affichée par votre téléphone au début de la sortie pour mesurer le décalage d'horloge.

![Onglet Images](images/images.png)

## 6. Envoyer (onglet 3. Envoi)

1. Vérifier le résumé : nombre d'images, instance, licence.
2. Donner un titre et choisir la visibilité. **Pour un premier essai : « Moi seul », sur 30 à 50 images.**
3. Confirmer. Un envoi interrompu reprend où il s'était arrêté si vous relancez sur le même dossier.

Le serveur traite ensuite les images (dont le floutage des visages et des plaques).

## 7. Suivre ses envois (onglet 4. Mes envois)

- « Actualiser » : liste et état des lots.
- « Voir la séquence dans QGIS » : couche des images telles qu'elles sont sur le serveur (1000 premières).
- « Changer la visibilité » : rendre public demande une confirmation.
- « Supprimer le lot » : supprime le lot, ses images et ses séquences sur le serveur. **Irréversible.** Vos fichiers
  locaux ne sont pas touchés.

## Dépannage

| Symptôme | Que faire |
|---|---|
| « La caméra a enregistré le GPS mais n'a jamais obtenu de position valide » | filmer après l'acquisition GPS (section 3), ou fournir un GPX |
| « La télémétrie existe mais SANS GPS » | GPS désactivé dans la caméra, ou vidéo retraitée après la caméra |
| L'outil d'extraction n'est pas détecté | indiquer le chemin complet de Python dans *Configuration* |
| La trace GPX ne recouvre pas la vidéo | vérifier la date de la trace et l'horloge de la caméra |
| Images « hors de la trace » | vérifier le fuseau et l'horloge de l'appareil |
| Presque toutes les images sont écartées | vidéo floue (faible lumière) ; le seuil se règle avec l'algorithme « Écarter les images floues » |
| Autre erreur | *Messages de journal > Python*, et le journal en bas de l'assistant |
