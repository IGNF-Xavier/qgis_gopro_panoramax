"""Fenetre du plugin.

Onglets : Configuration (compte + outil d'extraction video) puis le parcours en 4 etapes
Video -> Images -> Envoi -> Mes envois. Messages dans la barre QGIS (QgsMessageBar), journal replie.
"""
from __future__ import annotations

import json
import os
from datetime import datetime

from qgis.core import (Qgis, QgsApplication, QgsProcessingAlgRunnerTask, QgsProcessingContext,
                       QgsProcessingFeedback, QgsProcessingOutputLayerDefinition, QgsProcessingUtils,
                       QgsProject, QgsSettings)
from qgis.gui import QgsCollapsibleGroupBox, QgsFileWidget, QgsMessageBar
from qgis.PyQt.QtCore import Qt, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices, QGuiApplication
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
                                 QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox,
                                 QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QTableWidget,
                                 QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from . import external, layers, qt_sharpness
from .core import service
from .core.auth import login, login_with_token
from .core.export import frames_geojson, quality_summary, track_geojson
from .core.history import UploadHistory
from .core.panoramax_api import KNOWN_INSTANCES, PanoramaxClient, licence_for, normalize_url
from .qgis_io import QgisTokenStore, QgisTransport
from .tasks import FuncTask, start

VISIBILITIES = [("Par defaut (compte / instance)", None), ("Moi seul (owner-only)", "owner-only"),
                ("Utilisateurs connectes (logged-only)", "logged-only"), ("Tout le monde (anyone)", "anyone")]
SETTINGS = "panoramax_gopro/"
TAB_CONFIG, TAB_VIDEO, TAB_IMAGES, TAB_SEND, TAB_UPLOADS = range(5)
OK, KO, TODO = "\u2714", "\u2718", "\u25CB"


def _history() -> UploadHistory:
    return UploadHistory(os.path.join(QgsApplication.qgisSettingsDirPath(), "panoramax_gopro", "uploads.json"))


def _file_widget(mode, title, flt="", settings_key=""):
    w = QgsFileWidget()
    w.setStorageMode(mode)
    w.setDialogTitle(title)
    if flt:
        w.setFilter(flt)
    w.setDefaultRoot(QgsSettings().value(SETTINGS + "dir", ""))
    if settings_key:
        w.fileChanged.connect(lambda p, k=settings_key: QgsSettings().setValue(SETTINGS + "dir", os.path.dirname(
            QgsFileWidget.splitFilePaths(p)[0] if QgsFileWidget.splitFilePaths(p) else p) if k == "file" else p))
    return w


def _next_button(text, slot):
    b = QPushButton(text)
    b.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    b.clicked.connect(slot)
    row = QHBoxLayout()
    row.addStretch(1)
    row.addWidget(b)
    return row


def _hint(text):
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setStyleSheet("color: palette(placeholder-text);")
    return lab


class _Feedback(QgsProcessingFeedback):
    """Retour d'un algorithme vers le journal de l'assistant (signaux : sans danger entre threads)."""

    info = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.last_error = ""
        self.canceled_by_user = False

    def pushInfo(self, text):
        super().pushInfo(text)
        self.info.emit(text)

    def pushWarning(self, text):
        super().pushWarning(text)
        self.info.emit("ATTENTION : " + text)

    def reportError(self, error, fatalError=False):
        super().reportError(error, fatalError)
        self.last_error = error
        self.info.emit("ERREUR : " + error)


class PanoramaxDialog(QDialog):
    def __init__(self, iface=None, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.setWindowTitle("Panoramax GoPro")
        self.resize(900, 680)
        self.store = QgisTokenStore()
        self.transport = QgisTransport()
        self.history = _history()
        self._busy = None
        self._extracting = False
        self.tool = {"ready": False, "cmd": None}
        self.rows = []
        lay = QVBoxLayout(self)
        self.bar = QgsMessageBar()
        self.bar.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        lay.addWidget(self.bar)
        top = QHBoxLayout()
        top.addWidget(QLabel("Instance :"))
        self.instance = QComboBox()
        self.instance.setEditable(True)
        for key in KNOWN_INSTANCES:
            self.instance.addItem(key)
        self.instance.setCurrentText(QgsSettings().value(SETTINGS + "instance", "ign"))
        self.instance.currentTextChanged.connect(self._instance_changed)
        top.addWidget(self.instance, 1)
        self.who = QLabel("")
        top.addWidget(self.who, 2)
        lay.addLayout(top)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.tabs.addTab(self._tab_config(), "\u2699 Configuration")
        self.tabs.addTab(self._tab_video(), "1. Video")
        self.tabs.addTab(self._tab_images(), "2. Images")
        self.tabs.addTab(self._tab_send(), "3. Envoi")
        self.tabs.addTab(self._tab_uploads(), "4. Mes envois")
        self.tabs.currentChanged.connect(self._tab_changed)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        lay.addWidget(self.progress)
        box = QgsCollapsibleGroupBox("Journal")
        box.setCollapsed(True)
        bl = QVBoxLayout(box)
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(140)
        bl.addWidget(self.log_box)
        lay.addWidget(box)
        self._refresh_who()
        self.refresh_tool_status()
        if not self.store.load(normalize_url(self.instance.currentText())):
            self.tabs.setCurrentIndex(TAB_CONFIG)  # premiere utilisation : on commence par configurer
        else:
            self.tabs.setCurrentIndex(TAB_VIDEO)

    # ------------------------------------------------------------ utilitaires --
    def log(self, text: str) -> None:
        self.log_box.appendPlainText(text)

    def info(self, text, level=Qgis.Info, seconds=8):
        self.log(text)
        self.bar.pushMessage("Panoramax", text, level, seconds)

    def warn(self, text):
        self.info(text, Qgis.Warning, 0)

    def client(self, need_token: bool = True) -> PanoramaxClient:
        url = normalize_url(self.instance.currentText())
        c = PanoramaxClient(url, transport=self.transport)
        c.token = self.store.load(url)
        if need_token and not c.token:
            raise RuntimeError("Non connecte a %s : ouvrez l'onglet « Configuration »." % url)
        return c

    def _instance_changed(self, text):
        QgsSettings().setValue(SETTINGS + "instance", text)
        self._refresh_who()

    def _refresh_who(self):
        try:
            tok = self.store.load(normalize_url(self.instance.currentText()))
        except Exception:
            tok = None
        if tok:
            self.who.setText("<span style='color:#2e7d32'>%s Connecte</span>" % OK)
        else:
            self.who.setText("<span style='color:#c62828'>%s Non connecte</span> "
                             "(onglet Configuration)" % KO)
        if hasattr(self, "conn_label"):
            self.conn_label.setText("<span style='color:%s'>%s %s</span>" % (
                ("#2e7d32", OK, "Connecte a %s" % normalize_url(self.instance.currentText())) if tok
                else ("#c62828", KO, "Non connecte")))

    def _tab_changed(self, i):
        if i == TAB_SEND:
            self.refresh_send_summary()
        elif i == TAB_UPLOADS and not self.rows and self.store.load(normalize_url(self.instance.currentText())):
            self.refresh_uploads()

    def goto(self, tab):
        self.tabs.setCurrentIndex(tab)

    def run_task(self, title, func, on_done, progress=True, on_claim=None):
        if self._busy is not None:
            self.bar.pushMessage("Panoramax", "Une operation est deja en cours.", Qgis.Info, 4)
            return None
        self.progress.setValue(0)
        self.progress.setVisible(progress)

        def done(result, error):
            self._busy = None
            self.progress.setVisible(False)
            self._set_enabled(True)
            if error is not None:
                self.warn("%s : %s" % (title.replace("Panoramax : ", ""), error))
                return
            on_done(result)

        task = FuncTask(title, func, done, on_message=self.log)
        task.progressChanged.connect(lambda v: self.progress.setValue(int(v)))
        if on_claim:
            task.claim.connect(on_claim)
        self._busy = task
        self._set_enabled(False)
        return start(task)

    def _set_enabled(self, on: bool):
        self.tabs.setEnabled(on)
        self.instance.setEnabled(on)

    def reject(self):
        self.cancel_current() if isinstance(self._busy, tuple) else (self._busy.cancel() if self._busy is not None else None)
        super().reject()

    def sink(self, name, group=None):
        """Sortie couche chargee dans le projet a la fin (comme la boite a outils de Processing)."""
        d = QgsProcessingOutputLayerDefinition("TEMPORARY_OUTPUT")
        d.destinationProject = QgsProject.instance()
        d.destinationName = name
        return d

    def run_alg(self, name, params, title, on_done=None, progress=True, lock=True, load=True):
        """Lance l'algorithme Processing `panoramax_gopro:<name>` en arriere-plan (QgsProcessingAlgRunnerTask)."""
        if self._busy is not None:
            self.bar.pushMessage("Panoramax", "Une operation est deja en cours.", Qgis.Info, 4)
            return None
        alg = QgsApplication.processingRegistry().algorithmById("panoramax_gopro:" + name)
        if alg is None:
            self.warn("Algorithme introuvable : panoramax_gopro:%s (fournisseur Processing non charge)." % name)
            return None
        context = QgsProcessingContext()
        context.setProject(QgsProject.instance())
        feedback = _Feedback()
        feedback.info.connect(self.log)
        feedback.progressChanged.connect(lambda v: self.progress.setValue(int(v)))
        task = QgsProcessingAlgRunnerTask(alg, params, context, feedback)

        def finished(ok, results):
            self._busy = None
            self._extracting = False
            self.progress.setVisible(False)
            self._set_enabled(True)
            self._busy_hook(False)
            if feedback.canceled_by_user and not ok:
                self.info("%s : annule." % title, Qgis.Info, 5)
                return
            if not ok:
                self.warn("%s : %s" % (title, feedback.last_error or "echec (voir le journal)."))
                return
            if load:
                try:
                    from processing.gui.Postprocessing import handleAlgorithmResults

                    handleAlgorithmResults(alg, context, feedback, False)
                except Exception as e:  # le chargement des couches ne doit pas masquer le resultat
                    self.log("Chargement des couches : %s" % e)
            if on_done:
                on_done(results, context)

        task.executed.connect(finished)
        self._busy = (task, feedback, context)  # references : sans elles Python detruit la tache
        self.progress.setValue(0)
        self.progress.setVisible(progress)
        if lock:
            self._set_enabled(False)
        self._busy_hook(True)
        QgsApplication.taskManager().addTask(task)
        return task

    def _busy_hook(self, running):
        self.btn_cancel_extract.setEnabled(running and self._extracting)
        self.btn_extract.setEnabled((not running) and bool(self.tool.get("ready")))

    def cancel_current(self):
        if self._busy is not None:
            task, feedback, _ = self._busy if isinstance(self._busy, tuple) else (self._busy, None, None)
            if feedback is not None:
                feedback.canceled_by_user = True
                feedback.cancel()
            task.cancel()

    # ------------------------------------------------------------ configuration --
    def _tab_config(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        # -- compte
        acc = QgsCollapsibleGroupBox("Compte Panoramax")
        al = QVBoxLayout(acc)
        al.addWidget(_hint("Le navigateur s'ouvre pour valider la connexion a l'instance choisie en haut de la fenetre. "
                           "Le jeton est range dans le gestionnaire d'authentification de QGIS (chiffre par le mot de passe maitre)."))
        self.conn_label = QLabel(self.who.text() if hasattr(self, "who") else "")
        al.addWidget(self.conn_label)
        row = QHBoxLayout()
        b = QPushButton("Se connecter (ouvre le navigateur)")
        b.clicked.connect(self.do_login)
        row.addWidget(b)
        b2 = QPushButton("Coller un jeton...")
        b2.clicked.connect(self.do_paste_token)
        row.addWidget(b2)
        b3 = QPushButton("Se deconnecter")
        b3.clicked.connect(self.do_logout)
        row.addWidget(b3)
        al.addLayout(row)
        lay.addWidget(acc)
        # -- outil video
        tool = QgsCollapsibleGroupBox("Extraction des images d'une video : outil externe")
        tl = QVBoxLayout(tool)
        tl.addWidget(_hint(
            "L'extraction demande un decodeur video, interdit dans un plugin QGIS : elle est confiee a l'outil "
            "<i>gopro2panoramax</i>, a installer une fois dans un Python du systeme (pas celui de QGIS). "
            "Le plugin le lance ensuite tout seul, en arriere-plan. Pas de video GoPro ? Cette partie est facultative."))
        grid = QGridLayout()
        self.steps = []
        for i in range(3):
            icon, text, btn = QLabel(TODO), QLabel(""), QPushButton("")
            icon.setFixedWidth(18)
            text.setWordWrap(True)
            text.setTextFormat(Qt.RichText)
            btn.setVisible(False)
            grid.addWidget(icon, i, 0, Qt.AlignTop)
            grid.addWidget(text, i, 1)
            grid.addWidget(btn, i, 2)
            self.steps.append((icon, text, btn))
        grid.setColumnStretch(1, 1)
        tl.addLayout(grid)
        form = QFormLayout()
        self.python = QLineEdit(QgsSettings().value(SETTINGS + "python", ""))
        self.python.setPlaceholderText("automatique (python, py -3, python3)")
        self.python.setToolTip("Chemin ou commande de votre Python, ex. C:\\Python312\\python.exe")
        form.addRow("Python a utiliser :", self.python)
        self.source = _file_widget(QgsFileWidget.GetDirectory, "Dossier de l'outil gopro2panoramax")
        self.source.setFilePath(QgsSettings().value(SETTINGS + "tool_source", ""))
        self.source.setToolTip("Dossier contenant pyproject.toml. Vide : l'outil est installe depuis la release GitHub du projet.")
        form.addRow("Dossier source de l'outil :", self.source)
        tl.addLayout(form)
        rb = QHBoxLayout()
        bchk = QPushButton("Verifier l'installation")
        bchk.clicked.connect(lambda: self.refresh_tool_status(save=True, notify=True))
        rb.addWidget(bchk)
        self.tool_summary = QLabel("")
        rb.addWidget(self.tool_summary, 1)
        tl.addLayout(rb)
        lay.addWidget(tool)
        lay.addStretch(1)
        lay.addLayout(_next_button("Commencer : 1. Video \u2192", lambda: self.goto(TAB_VIDEO)))
        return w

    def _copy(self, text):
        QGuiApplication.clipboard().setText(text)
        self.bar.pushMessage("Panoramax", "Commande copiee : collez-la dans un terminal (PowerShell).", Qgis.Info, 5)

    def refresh_tool_status(self, save=False, notify=False):
        """Diagnostic en arriere-plan de l'outil externe, affiche etape par etape avec l'action a faire."""
        if save:
            QgsSettings().setValue(SETTINGS + "python", self.python.text().strip())
            QgsSettings().setValue(SETTINGS + "tool_source", self.source.filePath())
        cfg = self.python.text().strip()
        self.tool_summary.setText("Verification...")

        def work(task):
            return external.diagnose(cfg)

        def done(result, error):
            self._tool_done(result, error, notify)

        task = FuncTask("Panoramax : verification de l'outil", work, done)
        start(task)

    def _tool_done(self, diag, error, notify):
        if error is not None or diag is None:
            self.tool_summary.setText("Verification impossible : %s" % error)
            return
        self.tool = diag
        info, cmd = diag["info"], diag["cmd"] or "python"
        source = self.source.filePath().strip()
        target = '"%s[extract]"' % source if source else '"%s"' % external.install_target()
        pip = "%s -m pip install --upgrade %s" % (cmd, target)
        steps = []
        if not info:
            steps.append((KO, "<b>Python non trouve.</b> Installez Python 3.10 ou plus (cochez « Add python.exe to PATH »), "
                              "ou indiquez son chemin ci-dessus.", "Ouvrir python.org",
                          lambda: QDesktopServices.openUrl(QUrl(external.PYTHON_URL))))
            steps += [(TODO, "Outil gopro2panoramax", None, None), (TODO, "Decodeur video (PyAV) et Pillow", None, None)]
        else:
            v = ".".join(str(x) for x in info["python"])
            if diag["python_ok"]:
                steps.append((OK, "Python %s detecte (%s)" % (v, cmd), None, None))
            else:
                steps.append((KO, "Python %s trop ancien : il faut 3.10 ou plus." % v, "Ouvrir python.org",
                              lambda: QDesktopServices.openUrl(QUrl(external.PYTHON_URL))))
            if info.get("gopro2panoramax"):
                steps.append((OK, "Outil gopro2panoramax %s" % info["gopro2panoramax"], None, None))
            else:
                steps.append((KO, "<b>Outil gopro2panoramax non installe.</b> Dans un terminal :<br><code>%s</code>" % pip,
                              "Copier la commande", lambda p=pip: self._copy(p)))
            if info.get("av") and info.get("PIL"):
                steps.append((OK, "Decodeur video (PyAV %s) et Pillow %s" % (info["av"], info["PIL"]), None, None))
            elif info.get("gopro2panoramax"):
                steps.append((KO, "<b>PyAV / Pillow manquants.</b> Dans un terminal :<br><code>%s</code>" % pip,
                              "Copier la commande", lambda p=pip: self._copy(p)))
            else:
                steps.append((TODO, "Decodeur video (PyAV) et Pillow : installes avec l'etape precedente", None, None))
        for (icon, text, btn), (mark, msg, label, action) in zip(self.steps, steps):
            icon.setText(mark)
            icon.setStyleSheet({OK: "color:#2e7d32", KO: "color:#c62828"}.get(mark, "color:gray"))
            text.setText(msg)
            try:
                btn.clicked.disconnect()
            except TypeError:
                pass
            btn.setVisible(bool(label))
            if label:
                btn.setText(label)
                btn.clicked.connect(action)
        ready = diag["ready"]
        self.tool_summary.setText("<span style='color:%s'>%s</span>" % (
            "#2e7d32" if ready else "#c62828", "Pret : l'extraction video est disponible." if ready
            else "Non pret : l'extraction video est indisponible (le reste du plugin fonctionne)."))
        self.btn_extract.setEnabled(ready)
        self.video_state.setText("" if ready else "<span style='color:#c62828'>%s Outil d'extraction non configure</span> "
                                 "\u2014 voir l'onglet Configuration." % KO)
        self.btn_setup.setVisible(not ready)
        if notify:
            self.info("Outil d'extraction : %s" % ("pret." if ready else "installation incomplete (voir Configuration)."),
                      Qgis.Success if ready else Qgis.Warning, 5)

    # --------------------------------------------------------------- connexion --
    def do_login(self):
        inst = self.instance.currentText().strip()
        self.run_alg("login", {"INSTANCE": inst}, "Connexion",
                     lambda res, ctx: (self.info("Connecte en tant que %s." % res.get("USER", "?"), Qgis.Success),
                                       self._refresh_who()), progress=False, load=False)

    def do_paste_token(self):
        text, ok = QInputDialog.getText(self, "Jeton Panoramax", "Collez votre jeton (profil > jetons) :")
        if not ok or not text.strip():
            return
        client = self.client(need_token=False)

        def work(task):
            mem = _MemoryStore()
            user = login_with_token(client, mem, text)
            return user, mem.token

        def done(result):
            user, token = result
            self.store.save(client.base_url, token, user=user.get("name", ""))
            self.info("Connecte en tant que %s." % user.get("name", "?"), Qgis.Success)
            self._refresh_who()

        self.run_task("Panoramax : verification du jeton", work, done, progress=False)

    def do_logout(self):
        self.store.delete(normalize_url(self.instance.currentText()))
        self._refresh_who()
        self.info("Jeton local supprime (il reste valide cote serveur tant qu'il n'est pas revoque sur votre profil).")

    # ------------------------------------------------------------------- video --
    def _tab_video(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(_hint("Extrait des images geolocalisees d'une ou plusieurs videos GoPro (une tous les N metres le long "
                            "du trajet). Le GPS de la camera est utilise ; a defaut, une trace GPX (telephone)."))
        self.video_state = QLabel("")
        self.video_state.setWordWrap(True)
        lay.addWidget(self.video_state)
        self.btn_setup = QPushButton("Configurer l'outil d'extraction...")
        self.btn_setup.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.btn_setup.clicked.connect(lambda: self.goto(TAB_CONFIG))
        lay.addWidget(self.btn_setup)
        form = QFormLayout()
        self.video = _file_widget(QgsFileWidget.GetMultipleFiles, "Videos GoPro", "Videos (*.mp4 *.MP4)", "file")
        self.video.fileChanged.connect(self._videos_changed)
        form.addRow("Video(s) :", self.video)
        self.gpx = _file_widget(QgsFileWidget.GetFile, "Trace GPX de secours", "GPX (*.gpx)", "file")
        self.gpx.lineEdit().setPlaceholderText("facultatif : utilise si le GPS de la camera est mauvais")
        form.addRow("Trace GPX de secours :", self.gpx)
        self.out_dir = _file_widget(QgsFileWidget.GetDirectory, "Dossier de sortie des images")
        form.addRow("Dossier de sortie :", self.out_dir)
        self.every = QDoubleSpinBox()
        self.every.setRange(1, 100)
        self.every.setValue(5)
        self.every.setSuffix(" m")
        self.every.setToolTip("Distance entre deux images le long du trajet.")
        form.addRow("Une image tous les :", self.every)
        adv = QgsCollapsibleGroupBox("Options avancees")
        adv.setCollapsed(True)
        af = QFormLayout(adv)
        self.offset_ms = QDoubleSpinBox()
        self.offset_ms.setRange(-10000, 10000)
        self.offset_ms.setSuffix(" ms")
        self.offset_ms.setToolTip("Decale la trace par rapport a la video (positif = plus tard).")
        af.addRow("Decalage trace/video :", self.offset_ms)
        self.blur_on = QCheckBox("Ecarter les images floues apres extraction")
        self.blur_on.setChecked(True)
        af.addRow("", self.blur_on)
        lay.addLayout(form)
        lay.addWidget(adv)
        rb = QHBoxLayout()
        b = QPushButton("Verifier le GPS")
        b.setToolTip("Lit le GPS de la video et affiche la trace dans QGIS, sans l'outil externe.")
        b.clicked.connect(self.do_inspect)
        rb.addWidget(b)
        self.btn_extract = QPushButton("Extraire les images")
        self.btn_extract.setEnabled(False)
        self.btn_extract.clicked.connect(self.do_extract)
        rb.addWidget(self.btn_extract)
        self.btn_cancel_extract = QPushButton("Annuler")
        self.btn_cancel_extract.setEnabled(False)
        self.btn_cancel_extract.clicked.connect(self.cancel_extract)
        rb.addWidget(self.btn_cancel_extract)
        lay.addLayout(rb)
        self.video_report = QPlainTextEdit()
        self.video_report.setReadOnly(True)
        self.video_report.setPlaceholderText("Le compte rendu du GPS et de l'extraction s'affiche ici.")
        lay.addWidget(self.video_report, 1)
        lay.addLayout(_next_button("Deja des images ? 2. Images \u2192", lambda: self.goto(TAB_IMAGES)))
        return w

    def _videos(self):
        return QgsFileWidget.splitFilePaths(self.video.filePath())

    def _videos_changed(self, _):
        vids = self._videos()
        if vids and not self.out_dir.filePath():
            self.out_dir.setFilePath(os.path.splitext(vids[0])[0] + "_images")

    def do_extract(self):
        videos, out = self._videos(), self.out_dir.filePath().strip()
        if not videos or not out:
            self.warn("Choisissez la ou les videos et le dossier de sortie.")
            return
        if not self.tool.get("ready"):
            self.warn("L'outil d'extraction n'est pas pret : onglet Configuration.")
            self.goto(TAB_CONFIG)
            return
        params = {"VIDEOS": videos, "GPX": self.gpx.filePath().strip() or None, "EVERY": self.every.value(),
                  "OFFSET_MS": self.offset_ms.value(), "BLUR_FILTER": self.blur_on.isChecked(),
                  "PYTHON": self.python.text().strip(), "OUTPUT_FOLDER": out,
                  "IMAGES": self.sink("Images (%s)" % os.path.basename(os.path.normpath(out)))}
        self.video_report.clear()
        self._extracting = True

        def done(res, ctx):
            self._extracting = False
            self.folder.setFilePath(out)
            if not self.title.text():
                self.title.setText(os.path.basename(os.path.normpath(out)))
            for lyr in QgsProject.instance().mapLayersByName("Images (%s)" % os.path.basename(os.path.normpath(out))):
                layers.style_images(lyr)
            self.info("Extraction terminee : %d images." % res.get("COUNT", 0), Qgis.Success)
            self.goto(TAB_IMAGES)

        task = self.run_alg("extract_video", params, "Extraction", done, lock=False)
        if task is None:
            self._extracting = False
            return
        self.bar.pushMessage("Panoramax", "Extraction en cours en arriere-plan : QGIS reste utilisable.", Qgis.Info, 5)
        self._busy[1].info.connect(self.video_report.appendPlainText)
        self.btn_cancel_extract.setEnabled(True)

    def cancel_extract(self):
        self.cancel_current()

    def do_inspect(self):
        videos = self._videos()
        if not videos:
            self.warn("Choisissez d'abord une video.")
            return
        gpx = self.gpx.filePath().strip() or None
        self.video_report.clear()

        def done(res, ctx):
            self.video_report.setPlainText(res.get("REPORT", ""))
            self.bar.pushMessage("Panoramax", "GPS verifie : trace ajoutee a la carte.", Qgis.Success, 5)
            if self.iface:
                self.iface.mapCanvas().refreshAllLayers()

        self.run_alg("inspect_video", {"VIDEO": videos[0], "GPX": gpx, "OFFSET_MS": self.offset_ms.value(),
                                       "TRACK": self.sink("Trace GPS (%s)" % os.path.basename(videos[0]))},
                     "Verification du GPS", done, progress=False)

    # ------------------------------------------------------------------ images --
    def _tab_images(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(_hint("Dossier de JPEG geolocalises (issus de l'etape Video, ou deja positionnes). "
                            "Verifiez-les sur la carte, ecartez les images floues, puis passez a l'envoi."))
        form = QFormLayout()
        self.folder = _file_widget(QgsFileWidget.GetDirectory, "Dossier d'images")
        self.folder.fileChanged.connect(self._folder_changed)
        form.addRow("Dossier d'images :", self.folder)
        lay.addLayout(form)
        row = QHBoxLayout()
        b = QPushButton("Voir sur la carte")
        b.setToolTip("Charge track.geojson et images.geojson du dossier (fleches orientees selon le cap).")
        b.clicked.connect(self.do_load_folder)
        row.addWidget(b)
        self.btn_blur = QPushButton("Ecarter les images floues")
        self.btn_blur.setToolTip("Les images floues sont deplacees dans le sous-dossier _flous ; rien n'est supprime.")
        self.btn_blur.clicked.connect(self.do_blur)
        if not qt_sharpness.available():
            self.btn_blur.setEnabled(False)
            self.btn_blur.setToolTip("Necessite numpy (absent de cette installation de QGIS).")
        row.addWidget(self.btn_blur)
        lay.addLayout(row)
        other = QgsCollapsibleGroupBox("Images prises autrement (appareil photo, telephone...) : les positionner avec un GPX")
        other.setCollapsed(True)
        of = QFormLayout(other)
        lab = _hint("Si vos images portent deja leur position, ignorez ce bloc. Sinon, indiquez la trace GPX : "
                    "chaque image est rapprochee de la trace par son heure de prise de vue. Les originaux ne sont pas "
                    "modifies : le resultat est une copie dans un nouveau dossier.")
        of.addRow(lab)
        self.tag_gpx = _file_widget(QgsFileWidget.GetFile, "Trace GPX associee", "GPX (*.gpx)", "file")
        of.addRow("Trace GPX :", self.tag_gpx)
        self.tag_tz = QDoubleSpinBox()
        self.tag_tz.setRange(-12, 14)
        self.tag_tz.setSingleStep(0.5)
        self.tag_tz.setSuffix(" h")
        self.tag_tz.setValue(datetime.now().astimezone().utcoffset().total_seconds() / 3600.0)
        self.tag_tz.setToolTip("Heure de l'appareil par rapport a UTC (France : +1 en hiver, +2 en ete).")
        of.addRow("Fuseau de l'heure des images :", self.tag_tz)
        self.tag_clock = QDoubleSpinBox()
        self.tag_clock.setRange(-3600, 3600)
        self.tag_clock.setSuffix(" s")
        self.tag_clock.setToolTip("Avance de l'horloge de l'appareil sur l'heure reelle (negatif = en retard).")
        of.addRow("Avance de l'horloge appareil :", self.tag_clock)
        self.tag_force = QCheckBox("Recalculer aussi les images deja positionnees")
        of.addRow("", self.tag_force)
        self.btn_tag = QPushButton("Positionner les images (cree une copie)")
        self.btn_tag.clicked.connect(self.do_geotag)
        of.addRow("", self.btn_tag)
        lay.addWidget(other)
        lay.addStretch(1)
        lay.addLayout(_next_button("3. Envoi \u2192", lambda: self.goto(TAB_SEND)))
        return w

    def _folder_changed(self, _):
        d = self.folder.filePath().strip()
        if d and not self.title.text():
            self.title.setText(os.path.basename(os.path.normpath(d)))

    def _folder(self):
        d = self.folder.filePath().strip()
        if not d or not os.path.isdir(d):
            self.warn("Choisissez un dossier d'images.")
            return None
        return d

    def do_load_folder(self):
        d = self._folder()
        if d:
            got = layers.load_folder(d)
            if got:
                self.info("Couches chargees : %s." % ", ".join(got), Qgis.Success, 4)
            else:
                self.warn("Pas de track.geojson / images.geojson dans ce dossier.")

    def do_blur(self):
        d = self._folder()
        if not d:
            return
        self.run_alg("filter_blur", {"FOLDER": d, "MIN_SCORE": 80.0, "RATIO": 0.5, "DRY_RUN": False}, "Nettete",
                     lambda res, ctx: self.info("Nettete : %d images, %d floues deplacees dans _flous/ (detail : sharpness.csv)."
                                                % (res["TOTAL"], res["REJECTED"]), Qgis.Info), load=False)

    def do_geotag(self):
        d = self._folder()
        gpx = self.tag_gpx.filePath().strip()
        if not d:
            return
        if not gpx or not os.path.exists(gpx):
            self.warn("Choisissez la trace GPX associee aux images.")
            return
        out = os.path.normpath(d) + "_geotagues"
        params = {"FOLDER": d, "GPX": gpx, "TZ": self.tag_tz.value(), "CLOCK_OFFSET": self.tag_clock.value(),
                  "OVERWRITE": self.tag_force.isChecked(), "OUTPUT_FOLDER": out,
                  "IMAGES": self.sink("Images positionnees (%s)" % os.path.basename(out))}

        def done(res, ctx):
            if res.get("TAGGED", 0) or os.path.isdir(out):
                self.folder.setFilePath(out)
                for lyr in QgsProject.instance().mapLayersByName("Images positionnees (%s)" % os.path.basename(out)):
                    layers.style_images(lyr)
            self.info("Images positionnees : %d (hors trace : %d). Copies dans %s (originaux intacts)."
                      % (res.get("TAGGED", 0), res.get("OUTSIDE", 0), out),
                      Qgis.Success if not res.get("OUTSIDE") else Qgis.Warning, 0)

        self.run_alg("geotag", params, "Positionnement des images", done)

    # ------------------------------------------------------------------- envoi --
    def _tab_send(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.send_summary = QLabel("")
        self.send_summary.setWordWrap(True)
        self.send_summary.setTextFormat(Qt.RichText)
        lay.addWidget(self.send_summary)
        form = QFormLayout()
        self.title = QLineEdit()
        self.title.setPlaceholderText("nom de la sequence sur Panoramax")
        form.addRow("Titre de la sequence :", self.title)
        self.visibility = QComboBox()
        for label, _ in VISIBILITIES:
            self.visibility.addItem(label)
        self.visibility.setCurrentIndex(1)  # premier envoi : prudence
        self.visibility.setToolTip("Vous pourrez la modifier ensuite dans « Mes envois ».")
        form.addRow("Visibilite :", self.visibility)
        lay.addLayout(form)
        lay.addWidget(_hint("Le flou des visages et des plaques est applique par le serveur. Un envoi interrompu "
                            "reprend la ou il s'etait arrete."))
        self.btn_upload = QPushButton("Envoyer sur Panoramax")
        self.btn_upload.clicked.connect(self.do_upload)
        lay.addWidget(self.btn_upload)
        lay.addStretch(1)
        lay.addLayout(_next_button("4. Mes envois \u2192", lambda: self.goto(TAB_UPLOADS)))
        return w

    def refresh_send_summary(self):
        d = self.folder.filePath().strip() if hasattr(self, "folder") else ""
        url = normalize_url(self.instance.currentText())
        lines = []
        if d and os.path.isdir(d):
            n = len(service.jpeg_files(d))
            lines.append("%s <b>%d images</b> dans %s" % (OK if n else KO, n, d))
            if n and not os.path.exists(os.path.join(d, service.SHARPNESS_CSV)):
                lines.append("%s Nettete non verifiee (etape 2, « Ecarter les images floues »)." % TODO)
        else:
            lines.append("%s Aucun dossier d'images choisi (etape 2)." % KO)
        lines.append("%s Instance : %s &mdash; licence : %s" % (
            OK if self.store.load(url) else KO, url, licence_for(url) or "inconnue, verifiez les conditions du site"))
        if not self.store.load(url):
            lines.append("%s Non connecte : onglet Configuration." % KO)
        self.send_summary.setText("<br>".join(lines))

    def do_upload(self):
        d = self._folder()
        if not d:
            self.goto(TAB_IMAGES)
            return
        files = service.jpeg_files(d)
        if not files:
            self.warn("Aucun JPEG dans ce dossier.")
            return
        inst = self.instance.currentText().strip()
        url = normalize_url(inst)
        if not self.store.load(url):
            self.warn("Non connecte a %s : onglet Configuration." % url)
            self.goto(TAB_CONFIG)
            return
        vis = VISIBILITIES[self.visibility.currentIndex()][1]
        licence = licence_for(url) or "inconnue : verifiez les conditions du site"
        note = "" if os.path.exists(os.path.join(d, service.SHARPNESS_CSV)) else "\n\nNettete non verifiee."
        ok = QMessageBox.question(
            self, "Envoyer ?",
            "Envoyer %d images vers %s ?\n\nLicence appliquee par l'instance : %s\nVisibilite : %s%s"
            % (len(files), url, licence, vis or "defaut", note))
        if ok != QMessageBox.Yes:
            return
        title = self.title.text().strip() or os.path.basename(os.path.abspath(d))

        def done(res, ctx):
            self.info("Envoi termine (lot %s). Le serveur traite maintenant les images : suivez l'etat dans « Mes envois »."
                      % res.get("UPLOAD_SET"), Qgis.Success, 0)
            self.goto(TAB_UPLOADS)
            self.refresh_uploads()

        self.run_alg("upload", {"FOLDER": d, "INSTANCE": inst, "TITLE": title,
                                "VISIBILITY": self.visibility.currentIndex()}, "Envoi des images", done, load=False)

    # ------------------------------------------------------------------ envois --
    def _tab_uploads(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Titre", "Cree (UTC)", "Images", "Etat", "Visibilite", "ID du lot"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table)
        row = QHBoxLayout()
        for label, slot in (("Actualiser", self.refresh_uploads), ("Voir la sequence dans QGIS", self.do_show_sequence),
                            ("Changer la visibilite...", self.do_visibility), ("Supprimer le lot...", self.do_delete)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row)
        return w

    def refresh_uploads(self):
        inst = self.instance.currentText().strip()
        if not self.store.load(normalize_url(inst)):
            self.warn("Non connecte a %s : onglet Configuration." % normalize_url(inst))
            return

        def done(res, ctx):
            lyr = QgsProcessingUtils.mapLayerFromString(res["OUTPUT"], ctx)
            rows = []
            for f in (lyr.getFeatures() if lyr else []):
                rows.append({"id": f["id"], "titre": f["titre"], "cree": f["cree"], "images": f["images"], "etat": f["etat"],
                             "visibilite": f["visibilite"], "sequences": [s for s in str(f["sequences"] or "").split(",") if s],
                             "dossier": f["dossier"]})
            self.rows = rows
            self.table.setRowCount(len(rows))
            for i, r in enumerate(rows):
                for j, v in enumerate((r["titre"], r["cree"], r["images"], r["etat"], r["visibilite"], r["id"])):
                    self.table.setItem(i, j, QTableWidgetItem(str(v)))
            self.table.resizeColumnsToContents()
            self.log("%d envoi(s)." % len(rows))

        self.run_alg("list_uploads", {"INSTANCE": inst, "OUTPUT": "TEMPORARY_OUTPUT"}, "Liste des envois", done,
                     progress=False, load=False)

    def _selected(self):
        r = self.table.currentRow()
        if r < 0 or r >= len(self.rows):
            self.bar.pushMessage("Panoramax", "Selectionnez d'abord un envoi dans la liste.", Qgis.Info, 4)
            return None
        return self.rows[r]

    def do_show_sequence(self):
        row = self._selected()
        if not row:
            return
        if not row["sequences"]:
            self.warn("Pas de sequence associee (traitement en cours ou lot supprime).")
            return
        name = "Panoramax %s" % (row["titre"] or row["id"][:8])
        self.run_alg("load_sequence", {"INSTANCE": self.instance.currentText().strip(), "UPLOAD_SET": row["id"],
                                       "OUTPUT": self.sink(name)}, "Lecture de la sequence",
                     lambda res, ctx: self.info("Sequence chargee sur la carte.", Qgis.Success, 4), progress=False)

    def do_visibility(self):
        row = self._selected()
        if not row:
            return
        labels = [l for l, v in VISIBILITIES if v]
        label, ok = QInputDialog.getItem(self, "Visibilite", "Nouvelle visibilite de « %s » :" % row["titre"], labels, 0, False)
        if not ok:
            return
        idx = labels.index(label)
        public = VISIBILITIES[1 + idx][1] == "anyone"
        if public and QMessageBox.question(
                self, "Publier ?", "Rendre ce lot (%s images) visible par tout le monde ?" % row["images"]) != QMessageBox.Yes:
            return
        self.run_alg("set_visibility", {"INSTANCE": self.instance.currentText().strip(), "UPLOAD_SET": row["id"],
                                        "VISIBILITY": idx, "CONFIRM": public}, "Visibilite",
                     lambda res, ctx: (self.info("Visibilite modifiee.", Qgis.Success, 4), self.refresh_uploads()),
                     progress=False, load=False)

    def do_delete(self):
        row = self._selected()
        if not row:
            return
        if QMessageBox.question(
                self, "Supprimer ?", "Supprimer « %s » (%s images) ?\n\nLe lot, ses images et ses sequences seront supprimes "
                "du serveur. Irreversible." % (row["titre"], row["images"])) != QMessageBox.Yes:
            return
        self.run_alg("delete_upload", {"INSTANCE": self.instance.currentText().strip(), "UPLOAD_SET": row["id"],
                                       "CONFIRM": True}, "Suppression",
                     lambda res, ctx: (self.info("Lot %s supprime." % row["id"], Qgis.Success, 4), self.refresh_uploads()),
                     progress=False, load=False)

class _MemoryStore:
    """Garde le jeton en memoire le temps du thread de connexion ; l'enregistrement se fait ensuite dans QGIS."""

    token = None

    def load(self, api_url):
        return self.token

    def save(self, api_url, token, token_id="", user=""):
        self.token = token

    def delete(self, api_url):
        self.token = None
