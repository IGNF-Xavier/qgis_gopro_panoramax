"""Outil externe `gopro2panoramax` (extraction des images d'une video), lance en arriere-plan.

L'extraction demande un decodeur video (PyAV/FFmpeg) : interdit dans un plugin QGIS. Elle est donc
confiee a l'outil installe separement, dans le Python du systeme (pas celui de QGIS : il garde ses
propres bibliotheques). Le plugin ne fait que le lancer (QProcess, sans bloquer QGIS), suivre son
avancement et recuperer le resultat.
"""
from __future__ import annotations

import re
import shlex
import sys
import tempfile
from typing import List, Optional

from qgis.PyQt.QtCore import QProcess, QProcessEnvironment

PYTHON_URL = "https://www.python.org/downloads/"
MIN_PYTHON = (3, 10)
CANDIDATES = ["python", "py -3", "python3"]
REPOSITORY = "https://github.com/IGNF-Xavier/qgis_gopro_panoramax"


def install_target() -> str:
    """Cible pip de l'outil d'extraction : la roue jointe a la release de meme version que le plugin.

    L'outil n'est pas publie sur PyPI : ne jamais proposer `pip install gopro2panoramax` seul.
    """
    from .core import __version__

    return "gopro2panoramax[extract] @ %s/releases/download/v%s/gopro2panoramax-%s-py3-none-any.whl" % (
        REPOSITORY, __version__, __version__)

_INSPECT = """
import sys, json
sys.path = [p for p in sys.path if p not in ('', '.')]
r = {'python': list(sys.version_info[:3])}
for m in ('gopro2panoramax', 'av', 'PIL'):
    try:
        v = getattr(__import__(m), '__version__', None)
        r[m] = str(v) if v else None
    except Exception:
        r[m] = None
print(json.dumps(r))
"""


def split_command(text: str) -> List[str]:
    """'py -3' -> ['py', '-3'] ; un chemin avec espaces doit etre entre guillemets."""
    text = (text or "").strip()
    if not text:
        return []
    if sys.platform == "win32":
        return [p.strip('"') for p in re.findall(r'"[^"]*"|\S+', text)]
    return shlex.split(text)


def clean_env(extra: Optional[dict] = None) -> QProcessEnvironment:
    """Environnement du Python externe : celui de QGIS (PYTHONHOME, PYTHONPATH...) ne doit pas fuiter dedans."""
    env = QProcessEnvironment.systemEnvironment()
    env.insert("PYTHONIOENCODING", "utf-8")
    env.insert("PYTHONUTF8", "1")
    for var in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "QGIS_PREFIX_PATH"):
        env.remove(var)
    for k, v in (extra or {}).items():
        env.insert(k, v)
    return env


def probe(python_cmd: str, timeout_ms: int = 15000, env: Optional[dict] = None) -> Optional[str]:
    """Version de l'outil si `python_cmd` sait importer gopro2panoramax, av et Pillow ; sinon None."""
    parts = split_command(python_cmd)
    if not parts:
        return None
    p = QProcess()
    p.setWorkingDirectory(tempfile.gettempdir())
    p.setProcessEnvironment(clean_env(env))
    p.start(parts[0], parts[1:] + ["-c", "import gopro2panoramax, av, PIL; print('v' + gopro2panoramax.__version__)"])
    if not p.waitForStarted(5000) or not p.waitForFinished(timeout_ms):
        p.kill()
        return None
    if p.exitCode() != 0:
        return None
    out = bytes(p.readAllStandardOutput()).decode("utf-8", "replace").strip()
    return out if out.startswith("v") else None


def detect(configured: str = "", env: Optional[dict] = None) -> Optional[str]:
    """Premier interpreteur utilisable parmi celui configure, `python`, `py -3`, `python3`."""
    for cand in [configured, "python", "py -3", "python3"]:
        if cand and probe(cand, env=env):
            return cand
    return None


_PROGRESS = re.compile(r"(\d+)\s*/\s*(\d+)\s+(?:images|nettete)")


def inspect_python(python_cmd: str, timeout_ms: int = 15000, env: Optional[dict] = None) -> Optional[dict]:
    """Etat d'un interpreteur : version de Python et presence de gopro2panoramax, av, Pillow. None si inutilisable."""
    import json

    parts = split_command(python_cmd)
    if not parts:
        return None
    p = QProcess()
    p.setWorkingDirectory(tempfile.gettempdir())
    p.setProcessEnvironment(clean_env(env))
    p.start(parts[0], parts[1:] + ["-c", _INSPECT])
    if not p.waitForStarted(5000) or not p.waitForFinished(timeout_ms):
        p.kill()
        return None
    if p.exitCode() != 0:
        return None
    try:
        return json.loads(bytes(p.readAllStandardOutput()).decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def diagnose(configured: str = "", env: Optional[dict] = None) -> dict:
    """Bilan pour l'ecran de configuration : {'cmd', 'info', 'ready', 'python_ok'}.

    `ready` : un interpreteur a tout ce qu'il faut. Sinon `cmd`/`info` decrivent le meilleur candidat
    (celui qui a deja le plus de briques), ou None si aucun Python n'est utilisable.
    """
    best = (None, None, -1)
    for cand in [configured.strip()] + CANDIDATES if configured and configured.strip() else CANDIDATES:
        info = inspect_python(cand, env=env)
        if not info:
            continue
        score = sum(1 for k in ("gopro2panoramax", "av", "PIL") if info.get(k))
        if score > best[2]:
            best = (cand, info, score)
        if score == 3:
            break
    cmd, info, score = best
    return {"cmd": cmd, "info": info, "ready": score == 3,
            "python_ok": bool(info) and tuple(info["python"][:2]) >= MIN_PYTHON}


def run_blocking(python_cmd: str, args: List[str], on_line=lambda t: None, on_progress=lambda d, n: None,
                 should_cancel=lambda: False, env: Optional[dict] = None):
    """Lance `python -u -m gopro2panoramax <args>` et attend la fin (a appeler depuis un thread / un algorithme).

    Retourne (code, dernieres_lignes). code = None si annule. Sans Qt : utilise subprocess.
    """
    import os
    import subprocess

    penv = os.environ.copy()
    for var in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "QGIS_PREFIX_PATH"):
        penv.pop(var, None)
    penv.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    penv.update(env or {})
    cmd = split_command(python_cmd) + ["-u", "-m", "gopro2panoramax"] + list(args)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=tempfile.gettempdir(), env=penv,
                            creationflags=flags)
    tail: List[str] = []
    import threading

    def pump():
        for raw in iter(proc.stdout.readline, b""):
            text = raw.decode("utf-8", "replace").strip()
            if not text.strip():
                continue
            tail.append(text)
            del tail[:-8]
            m = _PROGRESS.search(text)
            if m:
                on_progress(int(m.group(1)), int(m.group(2)))
            on_line(text)

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    cancelled = False
    while proc.poll() is None:
        if should_cancel():
            proc.kill()
            cancelled = True
            break
        t.join(0.2)
    proc.wait()
    t.join(2)
    proc.stdout.close()
    return (None if cancelled else proc.returncode), list(tail)
