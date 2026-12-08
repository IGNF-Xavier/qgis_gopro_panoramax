"""Copie le coeur Python pur (gopro2panoramax) dans le plugin QGIS : panoramax_gopro/core.

Exclus : cli.py, __main__.py (interdit dans un plugin), frames.py (PyAV = binaire).
Usage : python sync_core.py
"""
import os
import shutil

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "gopro2panoramax", "src", "gopro2panoramax")
DST = os.path.join(ROOT, "qgis_panoramax_gopro", "panoramax_gopro", "core")
EXCLUDE = {"cli.py", "__main__.py", "frames.py", "__pycache__"}

if os.path.isdir(DST):
    shutil.rmtree(DST)
os.makedirs(DST)
for name in sorted(os.listdir(SRC)):
    if name in EXCLUDE or not name.endswith(".py"):
        continue
    shutil.copy2(os.path.join(SRC, name), os.path.join(DST, name))
    print("copie", name)
