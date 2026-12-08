"""Journal local des envois (complete la liste du serveur, sert aussi de memoire des dossiers sources)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional

from .auth import default_config_dir
from .panoramax_api import normalize_url


class UploadHistory:
    def __init__(self, path: Optional[str] = None):
        self.path = path or os.path.join(default_config_dir(), "uploads.json")

    def all(self, api_url: Optional[str] = None) -> List[dict]:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return []
        if api_url:
            api_url = normalize_url(api_url)
            data = [e for e in data if e.get("api_url") == api_url]
        return data

    def _write(self, entries: List[dict]) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(entries, f, indent=2, ensure_ascii=False)

    def add(self, api_url: str, upload_set_id: str, title: str, folder: str, nb_files: int) -> None:
        entries = [e for e in self.all() if not (e.get("api_url") == normalize_url(api_url)
                                                  and e.get("upload_set_id") == upload_set_id)]
        entries.append({
            "api_url": normalize_url(api_url), "upload_set_id": upload_set_id, "title": title,
            "folder": os.path.abspath(folder), "nb_files": nb_files, "status": "envoi en cours",
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        self._write(entries)

    def update(self, api_url: str, upload_set_id: str, **fields) -> Optional[dict]:
        entries = self.all()
        hit = None
        for e in entries:
            if e.get("api_url") == normalize_url(api_url) and e.get("upload_set_id") == upload_set_id:
                e.update(fields)
                hit = e
        if hit:
            self._write(entries)
        return hit

    def find(self, api_url: str, upload_set_id: str) -> Optional[dict]:
        for e in self.all(api_url):
            if e.get("upload_set_id") == upload_set_id:
                return e
        return None
