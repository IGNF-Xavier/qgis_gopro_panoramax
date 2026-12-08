"""Authentification Panoramax integree : jeton obtenu via le navigateur, sans copier-coller.

Principe (identique au client officiel) :
  1. on demande un jeton non reclame a l'API ;
  2. on ouvre dans le navigateur la page qui le rattache au compte de l'utilisateur ;
  3. on attend que l'API accepte le jeton, puis on le range dans un `TokenStore`.

Le stockage est injectable : la CLI utilise un fichier ; le plugin QGIS fournira un
`TokenStore` base sur le gestionnaire d'authentification de QGIS (QgsAuthManager),
comme le plugin Geoplateforme.
"""
from __future__ import annotations

import json
import os
import time
from typing import Callable, Dict, Optional

from .panoramax_api import ApiError, PanoramaxClient, normalize_url


class AuthError(Exception):
    pass


class TokenStore:
    """Interface de stockage des jetons, un par instance."""

    def load(self, api_url: str) -> Optional[str]:
        raise NotImplementedError

    def save(self, api_url: str, token: str, token_id: str = "", user: str = "") -> None:
        raise NotImplementedError

    def delete(self, api_url: str) -> None:
        raise NotImplementedError


def default_config_dir() -> str:
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "gopro2panoramax")


class FileTokenStore(TokenStore):
    def __init__(self, path: Optional[str] = None):
        self.path = path or os.path.join(default_config_dir(), "credentials.json")

    def _read(self) -> Dict[str, dict]:
        try:
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def load(self, api_url):
        return (self._read().get(normalize_url(api_url)) or {}).get("token")

    def save(self, api_url, token, token_id="", user=""):
        data = self._read()
        data[normalize_url(api_url)] = {"token": token, "token_id": token_id, "user": user}
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def delete(self, api_url):
        data = self._read()
        if data.pop(normalize_url(api_url), None) is not None:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)


def login(
    client: PanoramaxClient,
    store: TokenStore,
    open_browser: Callable[[str], object],
    description: str = "gopro2panoramax",
    timeout: float = 300.0,
    poll: float = 2.0,
    on_wait: Optional[Callable[[float], None]] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Parcours de connexion complet. Retourne les infos utilisateur (`/api/users/me`)."""
    info = client.generate_token(description)
    jwt = info.get("jwt_token")
    if not jwt:
        raise AuthError("Reponse inattendue de l'API : pas de jeton.")
    open_browser(client.claim_url(info))
    probe = PanoramaxClient(client.base_url, token=jwt, transport=client.transport, timeout=client.timeout)
    t0 = time.time()
    while True:
        try:
            user = probe.me()
            break
        except ApiError as e:
            if e.status not in (401, 403):
                raise
        elapsed = time.time() - t0
        if elapsed > timeout:
            raise AuthError("Connexion non validee dans le navigateur (delai de %d s depasse)." % timeout)
        if on_wait:
            on_wait(elapsed)
        sleep(poll)
    store.save(client.base_url, jwt, token_id=info.get("id", ""), user=user.get("name", ""))
    client.token = jwt
    return user


def login_with_token(client: PanoramaxClient, store: TokenStore, token: str) -> dict:
    """Variante manuelle : jeton colle par l'utilisateur (verifie avant d'etre enregistre)."""
    probe = PanoramaxClient(client.base_url, token=token.strip(), transport=client.transport, timeout=client.timeout)
    try:
        user = probe.me()
    except ApiError as e:
        raise AuthError("Jeton refuse par le serveur (%s)." % e) from e
    store.save(client.base_url, token.strip(), user=user.get("name", ""))
    client.token = token.strip()
    return user
