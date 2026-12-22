"""Russian PySide6 production studio for the auto_doc pipeline."""
from __future__ import annotations

import contextlib
import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

from PySide6.QtCore import QBuffer, QIODevice, QSettings, QSize, QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QFontDatabase, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QInputDialog,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox,
    QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .core import parse_script
from .cli import get_output_dir, preflight_pipeline, run_pipeline
from .media import ffmpeg_binary, make_narration
from .scenario_generator import generate_scenario, random_topic
from .project_analysis import analyze_script, demo_checks
from .cloud_auth import (CloudAuthClient, CloudAuthError, cloud_error_text,
                         get_provider_api_key)


ACCENT = "#8b5cf6"
VOICE_MODELS_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/"
# Supabase publishable keys are designed for use in client applications. Access is
# still controlled by Supabase Auth and the row-level security policies in the schema.
SUPABASE_PROJECT_URL = "https://nngsvtiuimfbieduggvy.supabase.co"
SUPABASE_PUBLISHABLE_KEY = "sb_publishable_cwKD20Y4HkpOB7Ua4ml_IQ_8eFz9tah"


def application_directory() -> Path:
    """Directory beside the executable, or the source project when run from Python."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_directory() -> Path:
    """PyInstaller's data-file directory, or the source project directory."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", application_directory()))
    return application_directory()


def circular_avatar(pixmap: QPixmap, size: int) -> QPixmap:
    """Crop an avatar to a clean circle for the profile preview and toolbar icon."""
    if pixmap.isNull():
        return QPixmap()
    source = pixmap.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
    result = QPixmap(size, size)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addEllipse(0, 0, size, size)
    painter.setClipPath(clip)
    painter.drawPixmap(0, 0, source)
    painter.end()
    return result


class SceneDialog(QDialog):
    def __init__(self, scene: dict[str, Any] | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Изменить сцену" if scene else "Новая сцена")
        self.setMinimumSize(700, 680)
        scene = scene or {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.scene_id = QLineEdit(str(scene.get("id", "scene")))
        self.chapter = QLineEdit(str(scene.get("chapter_title", "")))
        keywords = scene.get("search_keywords", [])
        self.keywords = QLineEdit(" ".join(keywords) if isinstance(keywords, list) else str(keywords))
        self.keywords.setPlaceholderText("например: underground tunnel stone")
        self.duration = QSpinBox()
        self.duration.setRange(1, 3600)
        self.duration.setSuffix(" сек минимум")
        self.duration.setValue(int(scene.get("min_duration_sec", 60)))
        self.narration = QPlainTextEdit(str(scene.get("narration", "")))
        self.narration.setMinimumHeight(240)
        self.video_path = QLineEdit(str(scene.get("video_path", "")))
        self.video_path.setPlaceholderText("Необязательно: выбрать видео с компьютера")
        self.video_button = QPushButton("Обзор…")
        self.video_button.clicked.connect(self._choose_video)
        video_row = QWidget()
        video_layout = QHBoxLayout(video_row)
        video_layout.setContentsMargins(0, 0, 0, 0)
        video_layout.addWidget(self.video_path, 1)
        video_layout.addWidget(self.video_button)
        form.addRow("ID сцены", self.scene_id)
        form.addRow("Заголовок главы", self.chapter)
        form.addRow("Ключевые слова, 2–4", self.keywords)
        form.addRow("Длительность", self.duration)
        form.addRow("Видеоряд этой сцены", video_row)
        form.addRow("Текст озвучки", self.narration)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _choose_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выбрать локальное видео", str(Path.home()),
            "Видеофайлы (*.mp4 *.mov *.mkv *.webm *.avi);;Все файлы (*.*)",
        )
        if path:
            self.video_path.setText(path)

    def value(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "id": self.scene_id.text().strip(),
            "narration": self.narration.toPlainText().strip(),
            "search_keywords": self.keywords.text().split(),
            "min_duration_sec": self.duration.value(),
        }
        if self.chapter.text().strip():
            value["chapter_title"] = self.chapter.text().strip()
        if self.video_path.text().strip():
            value["video_path"] = self.video_path.text().strip()
        return value


class ScenarioGeneratorDialog(QDialog):
    """Collect topic options and preview a locally generated, editable draft."""

    def __init__(self, parent: QWidget | None = None, speed_percent: int = 100):
        super().__init__(parent)
        self.setWindowTitle("Генератор сценариев · DeepFrame Studio")
        self.resize(760, 820)
        self.setMinimumSize(660, 700)
        self.generated_scenes: list[dict[str, Any]] | None = None
        self.speed_percent = max(80, min(130, int(speed_percent)))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)
        title = QLabel("Сценарий начинается с идеи")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel("Задай тему или выбери случайную. Черновик создаётся локально и сразу открывается в редакторе сцен.")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        form = QFormLayout()
        self.topic = QLineEdit()
        self.topic.setPlaceholderText("Например: тайны глубокого океана")
        topic_row = QWidget()
        topic_layout = QHBoxLayout(topic_row)
        topic_layout.setContentsMargins(0, 0, 0, 0)
        topic_layout.addWidget(self.topic, 1)
        self.random_button = QPushButton("🎲 Случайная тема")
        self.random_button.clicked.connect(self.pick_random_topic)
        topic_layout.addWidget(self.random_button)
        form.addRow("Тема", topic_row)

        self.keywords = QLineEdit()
        self.keywords.setPlaceholderText("2–4 английских слова, например: ocean deep sea")
        form.addRow("Поиск видеоряда", self.keywords)

        self.language = QComboBox()
        self.language.addItem("Русский", "ru")
        self.language.addItem("English", "en")
        self.language.currentIndexChanged.connect(self._invalidate_preview)
        form.addRow("Язык озвучки", self.language)

        self.duration = QComboBox()
        for minutes in (1, 3, 5, 10, 15, 20):
            self.duration.addItem(f"{minutes} мин", minutes)
        self.duration.setCurrentIndex(1)
        self.duration.currentIndexChanged.connect(self._invalidate_preview)
        form.addRow("Целевая длительность", self.duration)

        self.style = QComboBox()
        for name in ("Документальный", "Интригующий разбор", "Научно-популярный"):
            self.style.addItem(name, name)
        self.style.currentIndexChanged.connect(self._invalidate_preview)
        form.addRow("Стиль подачи", self.style)
        layout.addLayout(form)

        self.notice = QLabel("Генератор работает без API и интернета. Он создаёт основу сценария, а не проверенную энциклопедическую статью: проверь факты и добавь источники перед озвучкой.")
        self.notice.setObjectName("smallHint")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)

        preview_label = QLabel("ПРЕДПРОСМОТР")
        preview_label.setObjectName("eyebrow")
        layout.addWidget(preview_label)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("После генерации здесь появятся главы, примерный объём и фрагменты текста.")
        self.preview.setMinimumHeight(230)
        layout.addWidget(self.preview, 1)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self.make_button = QPushButton("✦  Сгенерировать черновик")
        self.make_button.setObjectName("primary")
        self.make_button.clicked.connect(self.make_draft)
        actions.addWidget(self.make_button)
        self.save_button = QPushButton("Открыть в редакторе")
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self.accept)
        actions.addWidget(self.save_button)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        layout.addLayout(actions)

        self.topic.textChanged.connect(self._invalidate_preview)
        self.keywords.textChanged.connect(self._invalidate_preview)

    def _invalidate_preview(self, *_args: Any) -> None:
        if self.generated_scenes is not None:
            self.generated_scenes = None
            self.save_button.setEnabled(False)
            self.preview.clear()
            self.preview.setPlaceholderText("Настройки изменились. Сгенерируй обновлённый черновик.")

    def pick_random_topic(self) -> None:
        option = random_topic(str(self.language.currentData()))
        self.topic.setText(option["title"])
        self.keywords.setText(" ".join(option["keywords"]))

    def make_draft(self) -> None:
        topic = self.topic.text().strip()
        if not topic:
            self.pick_random_topic()
            topic = self.topic.text().strip()
        keywords = self.keywords.text().split()
        if not keywords:
            keywords = ["documentary footage", "cinematic landscape"]
        if not 2 <= len(keywords) <= 4:
            QMessageBox.warning(self, "Проверь ключевые слова", "Укажи от 2 до 4 английских слов для поиска видеоряда.")
            return
        try:
            self.generated_scenes = generate_scenario(
                topic,
                minutes=int(self.duration.currentData()),
                language=str(self.language.currentData()),
                style=str(self.style.currentData()),
                keywords=keywords,
                words_per_minute=round(140 * self.speed_percent / 100),
            )
        except (TypeError, ValueError) as exc:
            QMessageBox.warning(self, "Не удалось создать сценарий", str(exc))
            return
        all_text = " ".join(scene["narration"] for scene in self.generated_scenes)
        words = len(all_text.split())
        planned = int(self.duration.currentData())
        rows = [
            f"{self.generated_scenes[0]['title']}",
            f"{len(self.generated_scenes)} сцен · около {words:,} слов · цель: {planned} мин",
            "Черновик без проверенных фактических утверждений. Добавь источники, затем отредактируй главы в редакторе.",
            "",
        ]
        for index, scene in enumerate(self.generated_scenes, 1):
            excerpt = scene["narration"].replace("\n", " ")
            if len(excerpt) > 260:
                excerpt = excerpt[:257].rsplit(" ", 1)[0] + "…"
            rows.extend([f"{index:02d}. {scene['chapter_title']}", excerpt, ""])
        self.preview.setPlainText("\n".join(rows))
        self.save_button.setEnabled(True)


class Worker(QThread):
    log = Signal(str)
    progress = Signal(str, int)
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, operation: str, config: Path, script: Path | None = None,
                 voice: dict[str, Any] | None = None,
                 api_key_overrides: dict[str, str] | None = None):
        super().__init__()
        self.operation, self.config, self.script = operation, config, script
        self.voice = voice or {}
        self.api_key_overrides = api_key_overrides or {}

    def run(self) -> None:
        try:
            if self.operation == "build":
                with contextlib.redirect_stdout(_SignalWriter(self.log)):
                    run_pipeline(self.config, self.script,
                                 voice_override=self.voice, progress_callback=self.progress.emit,
                                 api_key_overrides=self.api_key_overrides)
                self.succeeded.emit("Видео и файлы проекта готовы.")
            else:
                output = output_directory(self.config)
                preview = output / ".cache" / "audio-preview"
                sample_text = (
                    "Под землёй Каппадокии скрывается целый город. Сегодня мы разберёмся, кто и зачем создал его в толще скалы."
                    if self.voice.get("engine") == "edge_tts" else
                    "Beneath the streets, a hidden world waits in silence. Step inside, and discover the story written in stone."
                )
                audio = make_narration(
                    {"id": "voice-preview", "narration": sample_text},
                    self.voice, preview,
                )
                self.succeeded.emit(str(audio))
        except Exception as exc:
            self.failed.emit(str(exc))


class _SignalWriter:
    def __init__(self, signal: Signal):
        self.signal = signal
        self.pending = ""

    def write(self, value: str) -> int:
        if not value:
            return 0
        self.pending += value
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            if line.strip():
                self.signal.emit(line)
        return len(value)

    def flush(self) -> None:
        if self.pending.strip():
            self.signal.emit(self.pending.strip())
        self.pending = ""


class ModelWorker(QThread):
    progress = Signal(int, str)
    succeeded = Signal(str, str)
    failed = Signal(str)

    def __init__(self, destination: Path):
        super().__init__()
        self.destination = destination

    def run(self) -> None:
        try:
            import requests
            self.destination.mkdir(parents=True, exist_ok=True)
            files = ["kokoro-v1.0.int8.onnx", "voices-v1.0.bin"]
            for index, filename in enumerate(files):
                target = self.destination / filename
                if not target.exists():
                    part = target.with_suffix(target.suffix + ".part")
                    url = VOICE_MODELS_URL + filename
                    with requests.get(url, stream=True, timeout=(20, 180)) as response:
                        response.raise_for_status()
                        total = int(response.headers.get("content-length", 0))
                        received = 0
                        with part.open("wb") as file:
                            for chunk in response.iter_content(1024 * 1024):
                                if chunk:
                                    file.write(chunk)
                                    received += len(chunk)
                                    percent = int(received * 100 / total) if total else 0
                                    self.progress.emit(percent, f"Загружаю {filename}…")
                    part.replace(target)
                self.progress.emit((index + 1) * 50, f"Готово: {filename}")
            self.succeeded.emit(str(self.destination / files[0]), str(self.destination / files[1]))
        except Exception as exc:
            self.failed.emit(str(exc))


class CloudAuthWorker(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, operation: str, project_url: str, public_key: str,
                 email: str = "", password: str = "", provider: str = "google"):
        super().__init__()
        self.operation = operation
        self.project_url = project_url
        self.public_key = public_key
        self.email = email
        self.password = password
        self.provider = provider

    def run(self) -> None:
        try:
            client = CloudAuthClient(self.project_url, self.public_key)
            if self.operation == "restore":
                payload = client.restore_session()
            elif self.operation == "signup":
                payload = client.sign_up(self.email, self.password)
            elif self.operation == "login":
                payload = client.sign_in(self.email, self.password)
            elif self.operation == "oauth":
                payload = client.sign_in_oauth(self.provider)
            else:
                raise CloudAuthError("Неизвестное действие аккаунта.")
            self.succeeded.emit({"client": client, "payload": payload, "operation": self.operation})
        except Exception as exc:
            self.failed.emit(cloud_error_text(exc))


class CloudOperationWorker(QThread):
    succeeded = Signal(str, object)
    failed = Signal(str)

    def __init__(self, operation: str, client: CloudAuthClient,
                 project_id: str = "", name: str = "", script: list[dict[str, Any]] | None = None):
        super().__init__()
        self.operation, self.client = operation, client
        self.project_id, self.name, self.script = project_id, name, script or []

    def run(self) -> None:
        try:
            if self.operation == "list":
                payload = self.client.list_projects()
            elif self.operation == "save":
                self.client.save_project(self.project_id, self.name, self.script)
                payload = None
            else:
                raise CloudAuthError("Неизвестная облачная операция.")
            self.succeeded.emit(self.operation, payload)
        except Exception as exc:
            self.failed.emit(cloud_error_text(exc))


class AdminRoleWorker(QThread):
    """Check the current account role without blocking the main window."""

    checked = Signal(bool, str)

    def __init__(self, client: CloudAuthClient, parent: Any = None):
        super().__init__(parent)
        self.client = client

    def run(self) -> None:
        try:
            self.client.admin_list_accounts()
            self.checked.emit(True, "")
        except Exception as exc:
            message = cloud_error_text(exc)
            lowered = message.casefold()
            denied = ("\u0434\u043e\u0441\u0442\u0443\u043f \u0437\u0430\u043f\u0440\u0435\u0449" in lowered
                      or "42501" in lowered or "permission denied" in lowered or "not authorized" in lowered)
            self.checked.emit(False, "" if denied else message)


class AdminConsoleDialog(QDialog):
    """Database browser for a server-verified administrator account."""

    def __init__(self, client: CloudAuthClient, parent: QWidget | None = None):
        super().__init__(parent)
        self.client: CloudAuthClient | None = client
        self.accounts: list[dict[str, Any]] = []
        self.projects: list[dict[str, Any]] = []
        self.setWindowTitle("Администрирование базы · DeepFrame Studio")
        self.resize(980, 720)
        self.setMinimumSize(760, 560)
        layout = QVBoxLayout(self)
        title = QLabel("Администратор базы данных")
        title.setStyleSheet("font-size:18pt;font-weight:700;color:#f5f4fb")
        layout.addWidget(title)
        info = QLabel("Создай отдельную учётную запись администратора здесь или войди в неё. После регистрации владелец базы выдаёт ей права через Supabase SQL Editor.")
        info.setWordWrap(True)
        info.setStyleSheet("color:#aaa8ba")
        layout.addWidget(info)

        actions = QHBoxLayout()
        self.refresh_button = QPushButton("\u041e\u0431\u043d\u043e\u0432\u0438\u0442\u044c \u0434\u0430\u043d\u043d\u044b\u0435")
        self.refresh_button.clicked.connect(self._refresh)
        actions.addWidget(self.refresh_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.status = QLabel("\u0417\u0430\u0433\u0440\u0443\u0436\u0430\u044e \u0434\u0430\u043d\u043d\u044b\u0435\u2026")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#bba4ff")
        layout.addWidget(self.status)

        self.tabs = QTabWidget()
        self.accounts_table = QTableWidget(0, 5)
        self.accounts_table.setHorizontalHeaderLabels(["Почта", "Зарегистрирован", "Имя", "Фамилия", "Сценарии"])
        self.projects_table = QTableWidget(0, 5)
        self.projects_table.setHorizontalHeaderLabels(["Название", "Пользователь", "Изменён", "Сцен", "ID записи"])
        for table in (self.accounts_table, self.projects_table):
            table.setAlternatingRowColors(True)
            table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            table.horizontalHeader().setStretchLastSection(True)
        self.tabs.addTab(self.accounts_table, "Пользователи")
        self.tabs.addTab(self.projects_table, "Сценарии")
        layout.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        self.edit_button = QPushButton("Изменить выбранную запись")
        self.edit_button.clicked.connect(self._edit_selected)
        self.delete_button = QPushButton("Удалить сценарий")
        self.delete_button.clicked.connect(self._delete_selected_project)
        close_button = QPushButton("Закрыть")
        close_button.clicked.connect(self.accept)
        footer.addWidget(self.edit_button)
        footer.addWidget(self.delete_button)
        footer.addStretch(1)
        footer.addWidget(close_button)
        layout.addLayout(footer)
        self._set_authorized(False)
        self._refresh()

    def _set_authorized(self, allowed: bool) -> None:
        self.tabs.setEnabled(allowed)
        self.refresh_button.setEnabled(allowed)
        self.edit_button.setEnabled(allowed)
        self.delete_button.setEnabled(allowed)

    def _login(self) -> None:
        email, password = self.email_edit.text().strip(), self.password_edit.text()
        if not email or not password:
            self.status.setText("Введи почту и пароль администратора.")
            return
        self.login_button.setEnabled(False)
        self.status.setText("Проверяю учётную запись и права администратора…")
        try:
            client = CloudAuthClient(SUPABASE_PROJECT_URL, SUPABASE_PUBLISHABLE_KEY, persist_session=False)
            client.sign_in(email, password)
            # RPCs return rows only after the server-side app_admins role check.
            accounts = client.admin_list_accounts()
            projects = client.admin_list_projects()
        except Exception as exc:
            self.login_button.setEnabled(True)
            self._set_authorized(False)
            self.status.setText(cloud_error_text(exc))
            return
        self.client = client
        self.password_edit.clear()
        self.accounts, self.projects = accounts, projects
        self._populate_tables()
        self._set_authorized(True)
        self.login_button.setEnabled(True)
        self.status.setText(f"Вход выполнен: {client.email}. Пользователей: {len(accounts)}, сценариев: {len(projects)}.")

    def _refresh(self) -> None:
        if not self.client:
            return
        try:
            self.accounts = self.client.admin_list_accounts()
            self.projects = self.client.admin_list_projects()
            self._populate_tables()
            self._set_authorized(True)
            self.status.setText(
                f"\u0414\u0430\u043d\u043d\u044b\u0435 \u043e\u0431\u043d\u043e\u0432\u043b\u0435\u043d\u044b. "
                f"\u041f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u0435\u0439: {len(self.accounts)}, "
                f"\u0441\u0446\u0435\u043d\u0430\u0440\u0438\u0435\u0432: {len(self.projects)}."
            )
        except Exception as exc:
            self._set_authorized(False)
            self.status.setText(cloud_error_text(exc))

    def _signup(self) -> None:
        email, password = self.email_edit.text().strip(), self.password_edit.text()
        if not email or not password:
            self.status.setText("Для отдельного админ-аккаунта введи почту и придумай пароль.")
            return
        if len(password) < 8:
            self.status.setText("Пароль должен содержать не менее 8 символов.")
            return
        try:
            client = CloudAuthClient(SUPABASE_PROJECT_URL, SUPABASE_PUBLISHABLE_KEY, persist_session=False)
            result = client.sign_up(email, password)
            user = result.get("user", {}) if isinstance(result, dict) else {}
            if client.session:
                self.status.setText("Отдельный аккаунт создан и выполнен вход. Теперь владелец базы должен добавить эту почту в app_admins через SQL.")
            elif user:
                self.status.setText("Отдельный аккаунт создан. Подтверди почту из письма, затем войди сюда; владелец базы должен выдать права через SQL.")
            else:
                self.status.setText("Запрос регистрации отправлен. Подтверди почту, затем войди отдельным аккаунтом администратора.")
        except Exception as exc:
            self.status.setText(cloud_error_text(exc))

    def _populate_tables(self) -> None:
        self.accounts_table.setRowCount(len(self.accounts))
        for row, account in enumerate(self.accounts):
            values = [account.get("email", ""), account.get("registered_at", ""),
                      account.get("first_name", ""), account.get("last_name", ""),
                      str(account.get("project_count", 0))]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                item.setData(Qt.ItemDataRole.UserRole, account.get("user_id", ""))
                self.accounts_table.setItem(row, col, item)
        self.projects_table.setRowCount(len(self.projects))
        for row, project in enumerate(self.projects):
            script = project.get("script", [])
            values = [project.get("name", ""), project.get("email", ""),
                      project.get("updated_at", ""), str(len(script) if isinstance(script, list) else "?"),
                      project.get("project_id", "")]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                item.setData(Qt.ItemDataRole.UserRole, project.get("project_id", ""))
                self.projects_table.setItem(row, col, item)
        self.accounts_table.resizeColumnsToContents()
        self.projects_table.resizeColumnsToContents()

    def _edit_selected(self) -> None:
        if self.tabs.currentIndex() == 0:
            row = self.accounts_table.currentRow()
            if row < 0 or not self.client:
                return
            account = self.accounts[row]
            first, ok = QInputDialog.getText(self, "Профиль пользователя", "Имя:", text=str(account.get("first_name", "")))
            if not ok:
                return
            last, ok = QInputDialog.getText(self, "Профиль пользователя", "Фамилия:", text=str(account.get("last_name", "")))
            if not ok:
                return
            try:
                self.client.admin_update_profile(str(account["user_id"]), first, last)
                self._refresh()
            except Exception as exc:
                self.status.setText(cloud_error_text(exc))
            return

        row = self.projects_table.currentRow()
        if row < 0 or not self.client:
            return
        project = self.projects[row]
        editor = QDialog(self)
        editor.setWindowTitle("Изменить облачный сценарий")
        editor.resize(760, 620)
        form_layout = QVBoxLayout(editor)
        name_edit = QLineEdit(str(project.get("name", "")))
        form_layout.addWidget(QLabel("Название"))
        form_layout.addWidget(name_edit)
        script_edit = QPlainTextEdit(json.dumps(project.get("script", []), ensure_ascii=False, indent=2))
        script_edit.setPlaceholderText("JSON-массив сцен")
        form_layout.addWidget(QLabel("Сцены (JSON)"))
        form_layout.addWidget(script_edit, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(editor.accept)
        buttons.rejected.connect(editor.reject)
        form_layout.addWidget(buttons)
        if editor.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            scenes = json.loads(script_edit.toPlainText())
            validation_path = Path(tempfile.gettempdir()) / f"deepframe-admin-{uuid.uuid4().hex}.json"
            try:
                validation_path.write_text(json.dumps(scenes, ensure_ascii=False), encoding="utf-8")
                parse_script(validation_path)
            finally:
                validation_path.unlink(missing_ok=True)
            self.client.admin_update_project(str(project["project_id"]), name_edit.text().strip(), scenes)
            self._refresh()
        except Exception as exc:
            QMessageBox.warning(self, "Изменение не сохранено", str(exc))

    def _delete_selected_project(self) -> None:
        row = self.projects_table.currentRow()
        if row < 0 or not self.client:
            self.status.setText("Выбери запись на вкладке «Сценарии».")
            return
        project = self.projects[row]
        answer = QMessageBox.question(self, "Удалить сценарий", f"Удалить сценарий «{project.get('name', '')}» из базы? Это действие нельзя отменить.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.client.admin_delete_project(str(project["project_id"]))
            self._refresh()
        except Exception as exc:
            self.status.setText(cloud_error_text(exc))


class StartupLoginDialog(QDialog):
    """Required sign-in gate shown before the editing workspace."""

    def __init__(self, settings: QSettings):
        super().__init__()
        self.settings = settings
        self.client: CloudAuthClient | None = None
        self.auth_worker: CloudAuthWorker | None = None
        self.setWindowTitle("Добро пожаловать · DeepFrame Studio")
        self.setMinimumSize(500, 570)
        self.resize(520, 610)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
        self.setStyleSheet("""
            QDialog, QWidget { background:#101117; color:#f5f4fb; }
            QLabel { color:#f5f4fb; background:transparent; }
            QLabel#muted { color:#a6a5b5; }
            QLabel#eyebrow { color:#bba4ff; font-size:9pt; font-weight:700; }
            QLineEdit, QComboBox { background:#191a23; color:#f4f3fa; border:1px solid #343541; border-radius:10px; padding:11px 12px; selection-background-color:#7548df; }
            QLineEdit:focus, QComboBox:focus { border:1px solid #9671ff; }
            QPushButton { background:#24232f; color:#f4f3fa; border:1px solid #383644; border-radius:10px; padding:11px 14px; }
            QPushButton:hover { background:#342c49; border-color:#66518d; }
            QPushButton#primary { background:#7548df; border:0; font-weight:700; }
            QPushButton#primary:hover { background:#875bed; }
            QPushButton#primary:disabled { background:#454052; color:#9995a6; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(9)
        title = QLabel("Добро пожаловать в DeepFrame")
        title.setStyleSheet("font-size:21pt;font-weight:750;color:#ffffff")
        layout.addWidget(title)
        subtitle = QLabel("Войди или зарегистрируйся, чтобы открыть рабочее пространство.")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        form = QFormLayout()
        form.setVerticalSpacing(12)
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("name@example.com")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Пароль (не менее 8 символов)")
        form.addRow("Почта", self.email_edit)
        form.addRow("Пароль", self.password_edit)
        layout.addLayout(form)
        self.status_label = QLabel("Вход и регистрация подключены к облаку DeepFrame Studio.")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        actions = QHBoxLayout()
        self.login_button = QPushButton("Войти")
        self.signup_button = QPushButton("Создать аккаунт")
        self.signup_button.setObjectName("primary")
        self.login_button.clicked.connect(lambda: self._start_auth("login"))
        self.signup_button.clicked.connect(lambda: self._start_auth("signup"))
        actions.addWidget(self.login_button)
        actions.addWidget(self.signup_button)
        layout.addLayout(actions)
        footer = QHBoxLayout()
        self.exit_button = QPushButton("Закрыть")
        self.exit_button.clicked.connect(self.reject)
        footer.addStretch(1)
        footer.addWidget(self.exit_button)
        layout.addLayout(footer)
        QTimer.singleShot(0, self._try_restore)

    def _connection(self) -> tuple[str, str]:
        return SUPABASE_PROJECT_URL, SUPABASE_PUBLISHABLE_KEY

    def _start_auth(self, operation: str) -> None:
        url, key = self._connection()
        email, password = self.email_edit.text().strip(), self.password_edit.text()
        if operation in {"login", "signup"} and (not email or not password):
            self.status_label.setText("Введи почту и пароль.")
            return
        if operation == "signup" and len(password) < 8:
            self.status_label.setText("Пароль для регистрации должен содержать минимум 8 символов.")
            return
        self._busy(True, "Подключаюсь к аккаунту…")
        self.auth_worker = CloudAuthWorker(operation, url, key, email, password)
        self.auth_worker.succeeded.connect(self._auth_succeeded)
        self.auth_worker.failed.connect(self._auth_failed)
        self.auth_worker.finished.connect(lambda: self._busy(False))
        self.auth_worker.start()

    def _try_restore(self) -> None:
        url, key = self._connection()
        if not url or not key:
            return
        self._busy(True, "Проверяю сохранённый вход…")
        self.auth_worker = CloudAuthWorker("restore", url, key)
        self.auth_worker.succeeded.connect(self._auth_succeeded)
        self.auth_worker.failed.connect(self._auth_failed)
        self.auth_worker.finished.connect(lambda: self._busy(False))
        self.auth_worker.start()

    def _auth_succeeded(self, result: dict[str, Any]) -> None:
        self.client = result["client"]
        operation, payload = result["operation"], result["payload"]
        if self.client.session:
            self.status_label.setText("\u0412\u0445\u043e\u0434 \u0432\u044b\u043f\u043e\u043b\u043d\u0435\u043d. "
                                      "\u041e\u0442\u043a\u0440\u044b\u0432\u0430\u044e \u043f\u0440\u0438\u043b\u043e\u0436\u0435\u043d\u0438\u0435\u2026")
            self.accept()
        elif operation == "signup" and isinstance(payload, dict) and payload.get("user"):
            self.status_label.setText("\u0410\u043a\u043a\u0430\u0443\u043d\u0442 \u0441\u043e\u0437\u0434\u0430\u043d. "
                                      "\u041f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438 \u043f\u043e\u0447\u0442\u0443 "
                                      "\u043f\u043e \u0441\u0441\u044b\u043b\u043a\u0435 \u0438\u0437 \u043f\u0438\u0441\u044c\u043c\u0430, "
                                      "\u0437\u0430\u0442\u0435\u043c \u0432\u043e\u0439\u0434\u0438.")
        elif operation == "restore":
            self.status_label.setText("\u0421\u043e\u0445\u0440\u0430\u043d\u0451\u043d\u043d\u043e\u0433\u043e "
                                      "\u0432\u0445\u043e\u0434\u0430 \u043d\u0435\u0442. "
                                      "\u0412\u0432\u0435\u0434\u0438 \u043f\u043e\u0447\u0442\u0443 \u0438 \u043f\u0430\u0440\u043e\u043b\u044c.")

    def _auth_failed(self, message: str) -> None:
        self.status_label.setText(message)

    def _busy(self, busy: bool, message: str = "") -> None:
        if message:
            self.status_label.setText(message)
        for button in (self.login_button, self.signup_button):
            button.setEnabled(not busy)


class ProfileDialog(QDialog):
    """Edit account display name and a compact cloud-stored avatar."""

    def __init__(self, client: CloudAuthClient, parent: QWidget | None = None):
        super().__init__(parent)
        self.client = client
        self.avatar_data = ""
        self.setWindowTitle("Мой профиль")
        self.setMinimumWidth(410)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        self.avatar_label = QLabel()
        self.avatar_label.setFixedSize(112, 112)
        self.avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar_label.setStyleSheet("background:#282536;border-radius:56px;color:#d5c8ff;font-size:24pt;font-weight:700")
        layout.addWidget(self.avatar_label, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.avatar_button = QPushButton("Выбрать аватар")
        self.avatar_button.clicked.connect(self._choose_avatar)
        layout.addWidget(self.avatar_button, alignment=Qt.AlignmentFlag.AlignHCenter)
        form = QFormLayout()
        self.first_name = QLineEdit()
        self.first_name.setPlaceholderText("Имя")
        self.last_name = QLineEdit()
        self.last_name.setPlaceholderText("Фамилия")
        form.addRow("Имя", self.first_name)
        form.addRow("Фамилия", self.last_name)
        email = QLineEdit(client.email)
        email.setReadOnly(True)
        form.addRow("Аккаунт", email)
        layout.addLayout(form)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._load_profile()

    def _load_profile(self) -> None:
        try:
            profile = self.client.get_profile()
            self.first_name.setText(str(profile.get("first_name", "")))
            self.last_name.setText(str(profile.get("last_name", "")))
            self.avatar_data = str(profile.get("avatar_data", ""))
            self._render_avatar()
        except Exception as exc:
            self.status.setText(cloud_error_text(exc))

    def _choose_avatar(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать изображение профиля", "", "Изображения (*.png *.jpg *.jpeg *.webp)")
        if not path:
            return
        pixmap = QPixmap(path)
        if pixmap.isNull():
            self.status.setText("Не удалось открыть это изображение.")
            return
        size = min(pixmap.width(), pixmap.height())
        pixmap = pixmap.copy((pixmap.width() - size) // 2, (pixmap.height() - size) // 2, size, size)
        pixmap = pixmap.scaled(256, 256, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not pixmap.save(buffer, "JPEG", 72):
            self.status.setText("Не удалось обработать изображение.")
            return
        self.avatar_data = base64.b64encode(bytes(buffer.data())).decode("ascii")
        self._render_avatar()

    def _render_avatar(self) -> None:
        if self.avatar_data:
            try:
                pixmap = QPixmap()
                pixmap.loadFromData(base64.b64decode(self.avatar_data))
                if not pixmap.isNull():
                    self.avatar_label.setPixmap(circular_avatar(pixmap, 112))
                    self.avatar_label.setText("")
                    return
            except Exception:
                pass
        initials = (self.first_name.text()[:1] + self.last_name.text()[:1]).upper() or "DF"
        self.avatar_label.setPixmap(QPixmap())
        self.avatar_label.setText(initials)

    def _save(self) -> None:
        try:
            self.client.save_profile(self.first_name.text().strip(), self.last_name.text().strip(), self.avatar_data)
            self.accept()
        except Exception as exc:
            self.status.setText(cloud_error_text(exc))


class CloudAccountDialog(QDialog):
    """Account setup, email login, Google login, and cloud script backup UI."""

    def __init__(self, settings: QSettings, parent: "AutoDocWindow"):
        super().__init__(parent)
        self.settings = settings
        self.main_window = parent
        self.client: CloudAuthClient | None = None
        self.auth_worker: CloudAuthWorker | None = None
        self.operation_worker: CloudOperationWorker | None = None
        self.setWindowTitle("Аккаунт и облачные сценарии")
        self.setMinimumWidth(590)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        intro = QLabel("Войди по почте или через соцсеть, чтобы сохранить сценарии в личном облаке. Видео остаются на твоём компьютере.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("name@example.com")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Пароль аккаунта")
        form.addRow("Почта", self.email_edit)
        form.addRow("Пароль", self.password_edit)
        layout.addLayout(form)

        self.status_label = QLabel("Аккаунт подключён к облаку DeepFrame Studio.")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        auth_row = QHBoxLayout()
        self.login_button = QPushButton("Войти")
        self.signup_button = QPushButton("Создать аккаунт")
        self.login_button.clicked.connect(lambda: self._start_auth("login"))
        self.signup_button.clicked.connect(lambda: self._start_auth("signup"))
        auth_row.addWidget(self.login_button)
        auth_row.addWidget(self.signup_button)
        layout.addLayout(auth_row)

        cloud_row = QHBoxLayout()
        self.save_cloud_button = QPushButton("↑ Сохранить сценарий")
        self.load_cloud_button = QPushButton("↓ Загрузить сценарий")
        self.signout_button = QPushButton("Выйти")
        self.save_cloud_button.clicked.connect(self._save_cloud)
        self.load_cloud_button.clicked.connect(self._list_cloud)
        self.signout_button.clicked.connect(self._sign_out)
        cloud_row.addWidget(self.save_cloud_button)
        cloud_row.addWidget(self.load_cloud_button)
        layout.addLayout(cloud_row)
        layout.addWidget(self.signout_button, alignment=Qt.AlignmentFlag.AlignRight)

        note = QLabel("Сценарии изолированы политиками безопасности базы данных. Не вставляй сюда service_role key.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        layout.addWidget(note)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self._update_account_ui()
        self._restore_saved_session()

    def _store_connection(self) -> tuple[str, str]:
        return SUPABASE_PROJECT_URL, SUPABASE_PUBLISHABLE_KEY

    def _start_auth(self, operation: str) -> None:
        url, key = self._store_connection()
        email, password = self.email_edit.text().strip(), self.password_edit.text()
        if operation in {"login", "signup"} and (not email or not password):
            self.status_label.setText("Введи почту и пароль.")
            return
        if operation == "signup" and len(password) < 8:
            self.status_label.setText("Для регистрации введи пароль минимум из 8 символов.")
            return
        self._set_busy(True, "Подключаюсь к Supabase…")
        self.auth_worker = CloudAuthWorker(operation, url, key, email, password)
        self.auth_worker.succeeded.connect(self._auth_succeeded)
        self.auth_worker.failed.connect(self._auth_failed)
        self.auth_worker.finished.connect(lambda: self._set_busy(False))
        self.auth_worker.start()

    def _restore_saved_session(self) -> None:
        url, key = self._store_connection()
        if not url or not key:
            return
        self._set_busy(True, "Проверяю сохранённый вход…")
        self.auth_worker = CloudAuthWorker("restore", url, key)
        self.auth_worker.succeeded.connect(self._auth_succeeded)
        self.auth_worker.failed.connect(self._auth_failed)
        self.auth_worker.finished.connect(lambda: self._set_busy(False))
        self.auth_worker.start()

    def _auth_succeeded(self, result: dict[str, Any]) -> None:
        self.client = result["client"]
        operation = result["operation"]
        payload = result["payload"]
        if self.client.session:
            message = f"Вход выполнен: {self.client.email or self.client.user_id}"
            if self.client.persistence_warning:
                message += "\n" + self.client.persistence_warning
            self.status_label.setText(message)
        elif operation == "signup" and isinstance(payload, dict) and payload.get("user"):
            self.status_label.setText("Аккаунт создан. Подтверди адрес по письму, затем нажми «Войти».")
        elif operation == "restore":
                self.status_label.setText("Сохранённого входа нет. Войди по почте или создай аккаунт.")
        self._update_account_ui()

    def _auth_failed(self, message: str) -> None:
        self.status_label.setText(message)
        self._update_account_ui()

    def _set_busy(self, busy: bool, message: str = "") -> None:
        if message:
            self.status_label.setText(message)
        for button in (self.login_button, self.signup_button,
                       self.save_cloud_button, self.load_cloud_button, self.signout_button):
            button.setEnabled(not busy)
        self._update_account_ui(busy=busy)

    def _update_account_ui(self, busy: bool = False) -> None:
        logged_in = bool(self.client and self.client.session)
        self.login_button.setEnabled(not busy and not logged_in)
        self.signup_button.setEnabled(not busy and not logged_in)
        has_script = bool(self.main_window.script_path and self.main_window.scenes)
        self.save_cloud_button.setEnabled(not busy and logged_in and has_script)
        self.load_cloud_button.setEnabled(not busy and logged_in)
        self.signout_button.setEnabled(not busy and logged_in)

    def _save_cloud(self) -> None:
        if not self.client or not self.client.session:
            return
        main = self.main_window
        if not main.script_path or not main.scenes:
            self.status_label.setText("Сначала открой или создай сценарий.")
            return
        path_key = hashlib.sha256(str(main.script_path.resolve()).encode("utf-8")).hexdigest()
        setting_key = f"cloud_project/{self.client.user_id}/{path_key}"
        project_id = str(self.settings.value(setting_key, "") or uuid.uuid4())
        self.settings.setValue(setting_key, project_id)
        project_name = str(main.script_meta.get("title") or main.script_path.stem)[:160]
        self._start_cloud_operation("save", project_id=project_id, name=project_name, script=main.scenes)

    def _list_cloud(self) -> None:
        if self.client and self.client.session:
            self._start_cloud_operation("list")

    def _start_cloud_operation(self, operation: str, *, project_id: str = "", name: str = "",
                               script: list[dict[str, Any]] | None = None) -> None:
        if not self.client:
            return
        self._set_busy(True, "Синхронизирую сценарии…")
        self.operation_worker = CloudOperationWorker(operation, self.client, project_id, name, script)
        self.operation_worker.succeeded.connect(self._cloud_operation_succeeded)
        self.operation_worker.failed.connect(self._auth_failed)
        self.operation_worker.finished.connect(lambda: self._set_busy(False))
        self.operation_worker.start()

    def _cloud_operation_succeeded(self, operation: str, payload: Any) -> None:
        if operation == "save":
            self.status_label.setText("Сценарий сохранён в личном облаке.")
            return
        records = payload or []
        if not records:
            self.status_label.setText("В облаке пока нет сценариев.")
            return
        labels = [f"{row.get('name', 'Без названия')} · {str(row.get('updated_at', ''))[:10]}" for row in records]
        selected, ok = QInputDialog.getItem(self, "Сценарии в облаке", "Выбери сценарий:", labels, 0, False)
        if not ok:
            return
        record = records[labels.index(selected)]
        destination, _ = QFileDialog.getSaveFileName(
            self, "Куда сохранить скачанный сценарий", str(Path.home() / f"{record.get('name', 'cloud-script')}.json"),
            "JSON (*.json)",
        )
        if not destination:
            return
        target = Path(destination)
        if target.suffix.lower() != ".json":
            target = target.with_suffix(".json")
        temporary = target.with_name(target.name + ".tmp")
        try:
            script = record.get("script")
            if not isinstance(script, list):
                raise ValueError("В выбранной облачной записи отсутствует список сцен.")
            temporary.write_text(json.dumps(script, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            parse_script(temporary)
            temporary.replace(target)
            self.main_window.load_script(target)
            if self.client:
                path_key = hashlib.sha256(str(target.resolve()).encode("utf-8")).hexdigest()
                setting_key = f"cloud_project/{self.client.user_id}/{path_key}"
                self.settings.setValue(setting_key, str(record.get("id", "")))
            self.status_label.setText(f"Сценарий загружен: {target}")
        except Exception as exc:
            with contextlib.suppress(OSError):
                temporary.unlink()
            self.status_label.setText(f"Не получилось загрузить сценарий: {exc}")

    def _sign_out(self) -> None:
        status = "Ты вышел из аккаунта."
        if self.client:
            try:
                self.client.sign_out()
            except Exception as exc:
                status = "Сессия удалена на этом компьютере. Сервер не подтвердил выход: " + cloud_error_text(exc)
        self.client = None
        self.status_label.setText(status)
        self._update_account_ui()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        worker_running = ((self.auth_worker and self.auth_worker.isRunning())
                          or (self.operation_worker and self.operation_worker.isRunning()))
        if worker_running:
            self.status_label.setText("Дождись завершения операции, затем закрой окно.")
            event.ignore()
            return
        super().closeEvent(event)


def output_directory(config_path: Path) -> Path:
    import yaml
    try:
        cfg = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot read settings file {config_path}: {exc}") from exc
    if not isinstance(cfg, dict):
        raise ValueError("config.yaml must contain a YAML object")
    # Relative output paths belong beside the selected config file, not beside
    # the EXE or the shell's current directory.
    return get_output_dir(cfg, config_path.resolve().parent)


def default_user_config_path() -> Path:
    """Location for first-run settings; always writable without Python or setup."""
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    return base / "DeepFrameStudio" / "config.yaml"


def ensure_default_user_config() -> Path:
    """Install app defaults, inheriting a packaged config when one is present."""
    path = default_user_config_path()
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        bundled_config = application_directory() / "config.yaml"
        if bundled_config.is_file():
            shutil.copy2(bundled_config, path)
        else:
            path.write_text(
                'output_dir: "output"\n'
                'voice:\n  engine: "edge_tts"\n  voice: "ru-RU-SvetlanaNeural"\n  speed: 1.0\n  language: "ru"\n',
                encoding="utf-8",
            )
    return path


class AutoDocWindow(QMainWindow):
    def __init__(self, cloud_client: CloudAuthClient | None = None):
        super().__init__()
        self.settings = QSettings("UnmappedEarth", "AutoDocStudio")
        self.cloud_client = cloud_client
        self.profile_values: dict[str, str] = {}
        self.setWindowTitle("DeepFrame Studio")
        self.resize(1440, 940)
        self.setMinimumSize(1100, 740)
        self.script_path: Path | None = None
        self.config_path: Path | None = None
        self.scenes: list[dict[str, Any]] = []
        self.script_meta: dict[str, Any] = {}
        self.worker: Worker | ModelWorker | None = None
        self.output_path: Path | None = None
        self._build_ui()
        self._apply_style()
        self._restore_recent_files()
        self._admin_role_worker: AdminRoleWorker | None = None
        if self.cloud_client and self.cloud_client.session:
            self._check_admin_role()

    def _build_ui(self) -> None:
        root = QWidget()
        shell = QHBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(244)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(18, 20, 18, 18)
        side.setSpacing(8)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        logo = QLabel()
        logo.setFixedSize(42, 42)
        pixmap = QPixmap(str(resource_directory() / "assets" / "deepframe-logo.png"))
        if not pixmap.isNull():
            logo.setPixmap(pixmap.scaled(42, 42, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation))
        brand_row.addWidget(logo)
        brand = QLabel("DeepFrame\nSTUDIO")
        brand.setObjectName("brand")
        brand.setMinimumWidth(0)
        brand.setWordWrap(False)
        brand_row.addWidget(brand, 1)
        side.addLayout(brand_row)
        workspace = QLabel("РАБОЧЕЕ ПРОСТРАНСТВО")
        workspace.setObjectName("eyebrow")
        side.addWidget(workspace)
        self.nav_buttons: list[QPushButton] = []
        for label, index, icon in [
            ("Проект", 0, "01"), ("Сценарий", 0, "02"),
            ("Генерация", 1, "03"), ("Проверка", 2, "04"), ("Экспорт", 3, "05"),
        ]:
            button = QPushButton(f"{icon}   {label}")
            button.setObjectName("nav")
            button.clicked.connect(lambda checked=False, i=index: self.show_step(i))
            self.nav_buttons.append(button)
            side.addWidget(button)
        side.addStretch(1)
        project_card = QFrame()
        project_card.setObjectName("sideCard")
        project_layout = QVBoxLayout(project_card)
        project_layout.addWidget(QLabel("ТЕКУЩИЙ ПРОЕКТ"))
        self.side_title = QLabel("Новый документальный фильм")
        self.side_title.setObjectName("sideTitle")
        self.side_title.setWordWrap(True)
        project_layout.addWidget(self.side_title)
        self.side_status = QLabel("Выбери сценарий и настройки")
        self.side_status.setObjectName("sideMuted")
        self.side_status.setWordWrap(True)
        project_layout.addWidget(self.side_status)
        side.addWidget(project_card)
        self.provider_note = QLabel("Pixabay · Свои видеоролики")
        self.provider_note.setObjectName("sideMuted")
        side.addWidget(self.provider_note)

        main = QWidget()
        main.setObjectName("main")
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        topbar = QFrame()
        topbar.setObjectName("topbar")
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(28, 10, 28, 10)
        self.breadcrumb = QLabel("Рабочее пространство   ›   Проект")
        self.breadcrumb.setObjectName("muted")
        top_layout.addWidget(self.breadcrumb)
        top_layout.addStretch(1)
        self.save_state = QLabel("●  Локальный проект")
        self.save_state.setObjectName("good")
        top_layout.addWidget(self.save_state)
        self.profile_button = QPushButton("◉")
        self.profile_button.setObjectName("profile")
        self.profile_button.setToolTip("Мой профиль")
        self.profile_button.setFixedSize(42, 42)
        self.profile_button.clicked.connect(self.open_profile)
        top_layout.addWidget(self.profile_button)
        self.logout_button = QPushButton("Выйти")
        self.logout_button.setObjectName("profileLogout")
        self.logout_button.clicked.connect(self.change_account)
        top_layout.addWidget(self.logout_button)
        self.admin_button = QPushButton("База данных")
        self.admin_button.setToolTip("\u041f\u0430\u043d\u0435\u043b\u044c \u0431\u0430\u0437\u044b \u0434\u043b\u044f \u0430\u0434\u043c\u0438\u043d\u0438\u0441\u0442\u0440\u0430\u0442\u043e\u0440\u0430")
        self.admin_button.clicked.connect(self.open_admin_console)
        self.admin_button.setVisible(False)
        top_layout.addWidget(self.admin_button)
        self._update_profile_button()
        main_layout.addWidget(topbar)

        self.step_buttons: list[QPushButton] = []
        stepper = QFrame()
        stepper.setObjectName("stepper")
        step_layout = QHBoxLayout(stepper)
        step_layout.setContentsMargins(26, 12, 26, 12)
        for i, text in enumerate(["Сценарий", "Генерация", "Проверка", "Экспорт"]):
            button = QPushButton(f"{i + 1:02d}   {text}")
            button.setObjectName("step")
            button.clicked.connect(lambda checked=False, idx=i: self.show_step(idx))
            self.step_buttons.append(button)
            step_layout.addWidget(button)
            if i < 3:
                sep = QLabel("›")
                sep.setObjectName("muted")
                step_layout.addWidget(sep)
        step_layout.addStretch(1)
        self.aspect = QLabel("20:00  /  16:9  /  Full HD")
        self.aspect.setObjectName("muted")
        step_layout.addWidget(self.aspect)
        main_layout.addWidget(stepper)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._setup_page())
        self.pages.addWidget(self._generation_page())
        self.pages.addWidget(self._review_page())
        self.pages.addWidget(self._export_page())
        main_layout.addWidget(self.pages, 1)
        shell.addWidget(sidebar)
        shell.addWidget(main, 1)
        self.setCentralWidget(root)
        self.show_step(0)

    def _scroll_page(self) -> tuple[QWidget, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(30, 26, 30, 24)
        layout.setSpacing(18)
        scroll.setWidget(body)
        return scroll, layout

    def _setup_page(self) -> QWidget:
        page, layout = self._scroll_page()
        layout.addWidget(self._heading("Начнём с вашей истории", "Создай сценарий здесь или загрузи свой JSON. Настройки приложения подготовлены автоматически."))

        files = self._card()
        files_layout = QFormLayout(files)
        self.script_edit = QLineEdit()
        self.script_edit.setPlaceholderText("Существующий script.json")
        script_row = self._file_row(self.script_edit, self.choose_script, "JSON (*.json)")
        script_row.layout().addWidget(self._make_button("＋ Новый сценарий", self.create_new_script))
        files_layout.addRow("Сценарий", script_row)
        self.config_edit = QLineEdit()
        self.config_edit.hide()
        layout.addWidget(files)

        generator_card = self._card()
        generator_layout = QHBoxLayout(generator_card)
        generator_copy = QVBoxLayout()
        generator_title = QLabel("ГЕНЕРАТОР СЦЕНАРИЯ")
        generator_title.setObjectName("sectionTitle")
        generator_copy.addWidget(generator_title)
        generator_hint = QLabel("Введи тему или выбери случайную идею. Полученные сцены откроются в редакторе.")
        generator_hint.setObjectName("muted")
        generator_hint.setWordWrap(True)
        generator_copy.addWidget(generator_hint)
        generator_layout.addLayout(generator_copy, 1)
        self.generator_button = QPushButton("✦  Создать сценарий")
        self.generator_button.setObjectName("primary")
        self.generator_button.clicked.connect(self.open_scenario_generator)
        generator_layout.addWidget(self.generator_button)
        layout.addWidget(generator_card)

        stats = QHBoxLayout()
        self.stat_scenes = self._stat_card("00", "Сцен")
        self.stat_words = self._stat_card("0", "Слов в тексте")
        self.stat_runtime = self._stat_card("—", "Примерный хронометраж")
        for card in [self.stat_scenes, self.stat_words, self.stat_runtime]:
            stats.addWidget(card)
        layout.addLayout(stats)

        content = QHBoxLayout()
        left = QVBoxLayout()
        scene_header = QHBoxLayout()
        title = QLabel("Сцены сценария")
        title.setObjectName("sectionTitle")
        scene_header.addWidget(title)
        scene_header.addStretch(1)
        self.add_button = QPushButton("+ Добавить")
        self.add_button.clicked.connect(self.add_scene)
        self.edit_button = QPushButton("Изменить")
        self.edit_button.clicked.connect(self.edit_scene)
        self.delete_button = QPushButton("Удалить")
        self.delete_button.clicked.connect(self.delete_scene)
        for button in (self.add_button, self.edit_button, self.delete_button):
            scene_header.addWidget(button)
        left.addLayout(scene_header)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по главе, ключевому слову или тексту…")
        self.search.textChanged.connect(self.refresh_table)
        left.addWidget(self.search)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "ГЛАВА", "КЛЮЧЕВЫЕ СЛОВА", "МИН."])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 44)
        self.table.setColumnWidth(1, 165)
        self.table.setColumnWidth(2, 210)
        self.table.setColumnWidth(3, 80)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(300)
        self.table.itemSelectionChanged.connect(self.show_selected_scene)
        self.table.doubleClicked.connect(self.edit_scene)
        left.addWidget(self.table)
        narration_card = self._card()
        narration_layout = QVBoxLayout(narration_card)
        narration_title = QLabel("ТЕКСТ ВЫБРАННОЙ СЦЕНЫ")
        narration_title.setObjectName("eyebrow")
        narration_layout.addWidget(narration_title)
        self.narration_preview = QPlainTextEdit()
        self.narration_preview.setReadOnly(True)
        self.narration_preview.setMinimumHeight(120)
        self.narration_preview.setPlaceholderText("Выбери сцену, чтобы увидеть её текст.")
        narration_layout.addWidget(self.narration_preview)
        audit_row = QHBoxLayout()
        self.audit_button = QPushButton("Проверить сценарий")
        self.audit_button.clicked.connect(self.analyze_script_readiness)
        audit_row.addWidget(self.audit_button)
        self.audit_result = QLabel("Проверка оценит длительность, сцены и источники перед генерацией.")
        self.audit_result.setObjectName("muted")
        self.audit_result.setWordWrap(True)
        audit_row.addWidget(self.audit_result, 1)
        narration_layout.addLayout(audit_row)
        left.addWidget(narration_card)
        content.addLayout(left, 7)

        right = QVBoxLayout()
        voice_card = self._card()
        voice_layout = QVBoxLayout(voice_card)
        voice_title = QLabel("AI-ОЗВУЧКА")
        voice_title.setObjectName("sectionTitle")
        voice_layout.addWidget(voice_title)
        self.voice_engine = QComboBox()
        self.voice_engine.addItem("Kokoro · естественная, локально", "kokoro")
        self.voice_engine.addItem("Русский Neural · естественный, онлайн", "edge_tts")
        self.voice_engine.addItem("Piper · офлайн", "piper")
        self.voice_engine.addItem("gTTS · через интернет", "gtts")
        voice_layout.addWidget(QLabel("Движок голоса"))
        voice_layout.addWidget(self.voice_engine)
        self.voice_name = QComboBox()
        self.voice_name.addItem("Michael · мужской, спокойный", "am_michael")
        self.voice_name.addItem("Adam · мужской, выразительный", "am_adam")
        self.voice_name.addItem("George · британский, низкий", "bm_george")
        self.voice_name.addItem("Sarah · женский, спокойный", "af_sarah")
        self.voice_name.addItem("Bella · женский, мягкий", "af_bella")
        self.voice_name_label = QLabel("Голос Kokoro")
        voice_layout.addWidget(self.voice_name_label)
        voice_layout.addWidget(self.voice_name)
        speed_row = QHBoxLayout()
        speed_row.addWidget(QLabel("Темп речи"))
        self.voice_speed = QSpinBox()
        self.voice_speed.setRange(80, 130)
        self.voice_speed.setValue(100)
        self.voice_speed.setSuffix(" %")
        self.voice_speed.valueChanged.connect(self._refresh_stats)
        self.voice_speed.valueChanged.connect(self._save_voice_speed)
        self.voice_engine.currentIndexChanged.connect(self._update_voice_controls)
        self.voice_name.currentIndexChanged.connect(self._save_voice_choice)
        speed_row.addStretch(1)
        speed_row.addWidget(self.voice_speed)
        voice_layout.addLayout(speed_row)
        self.voice_status = QLabel("Звук синтезируется во время локальной сборки.")
        self.voice_status.setObjectName("muted")
        self.voice_status.setWordWrap(True)
        voice_layout.addWidget(self.voice_status)
        voice_actions = QVBoxLayout()
        self.preview_voice_button = QPushButton("Пример голоса")
        self.preview_voice_button.clicked.connect(self.preview_voice)
        voice_actions.addWidget(self.preview_voice_button)
        self.download_voice_button = QPushButton("↓  Скачать Kokoro")
        self.download_voice_button.clicked.connect(self.download_voice)
        voice_actions.addWidget(self.download_voice_button)
        voice_layout.addLayout(voice_actions)
        right.addWidget(voice_card)

        design_card = self._card()
        design_layout = QVBoxLayout(design_card)
        design_title = QLabel("ВИЗУАЛЬНЫЙ ВЫВОД")
        design_title.setObjectName("sectionTitle")
        design_layout.addWidget(design_title)
        for text in ["1920 × 1080 · Full HD", "30 кадров/с · MP4 H.264", "Прозрачные субтитры поверх видео"]:
            label = QLabel("✓   " + text)
            label.setObjectName("muted")
            design_layout.addWidget(label)
        hint = QLabel("Темп речи подбирается к цели около 20 минут. Точную длительность покажет готовая озвучка.")
        hint.setObjectName("smallHint")
        hint.setWordWrap(True)
        design_layout.addWidget(hint)
        right.addWidget(design_card)
        right.addStretch(1)
        content.addLayout(right, 4)
        layout.addLayout(content)

        footer = QHBoxLayout()
        footer.addWidget(QLabel("Новый сценарий можно написать здесь. Изменения сохраняются автоматически."), 1)
        self.build_button = QPushButton("Создать видео")
        self.build_button.setObjectName("primary")
        self.build_button.clicked.connect(self.start_build)
        footer.addWidget(self.build_button)
        layout.addLayout(footer)
        return page

    def _generation_page(self) -> QWidget:
        page, layout = self._scroll_page()
        layout.addWidget(self._heading("Собираем ваш фильм", "Озвучиваем сцены, подбираем видеоряд и синхронизируем субтитры."))
        card = self._card()
        card_layout = QVBoxLayout(card)
        row = QHBoxLayout()
        icon = QLabel("◉")
        icon.setObjectName("progressIcon")
        row.addWidget(icon)
        info = QVBoxLayout()
        self.generation_title = QLabel("Готово к запуску")
        self.generation_title.setObjectName("sectionTitle")
        self.generation_subtitle = QLabel("Сцены монтируются автоматически; готовый ролик сохраняется только на этом компьютере.")
        self.generation_subtitle.setObjectName("muted")
        info.addWidget(self.generation_title)
        info.addWidget(self.generation_subtitle)
        row.addLayout(info, 1)
        self.generation_badge = QLabel("ОЖИДАНИЕ")
        self.generation_badge.setObjectName("badge")
        row.addWidget(self.generation_badge)
        card_layout.addLayout(row)
        self.generation_progress = QProgressBar()
        self.generation_progress.setRange(0, 100)
        self.generation_progress.setValue(0)
        card_layout.addWidget(self.generation_progress)
        self.current_task = QLabel("Ожидает запуска")
        self.current_task.setObjectName("muted")
        card_layout.addWidget(self.current_task)
        layout.addWidget(card)
        log_card = self._card()
        log_layout = QVBoxLayout(log_card)
        log_head = QHBoxLayout()
        log_title = QLabel("ЖУРНАЛ ПРОИЗВОДСТВА")
        log_title.setObjectName("eyebrow")
        log_head.addWidget(log_title)
        log_head.addStretch(1)
        self.log_live = QLabel("●  LIVE")
        self.log_live.setObjectName("good")
        log_head.addWidget(self.log_live)
        log_layout.addLayout(log_head)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(400)
        self.log.setPlaceholderText("События сборки появятся здесь.")
        log_layout.addWidget(self.log)
        layout.addWidget(log_card, 1)
        footer = QHBoxLayout()
        self.retry_button = QPushButton("← Вернуться к сценарию")
        self.retry_button.clicked.connect(lambda: self.show_step(0))
        footer.addWidget(self.retry_button)
        footer.addStretch(1)
        self.review_button = QPushButton("Перейти к проверке →")
        self.review_button.setObjectName("primary")
        self.review_button.setEnabled(False)
        self.review_button.clicked.connect(self.open_review)
        footer.addWidget(self.review_button)
        layout.addLayout(footer)
        return page

    def _review_page(self) -> QWidget:
        page, layout = self._scroll_page()
        title_row = QHBoxLayout()
        title_row.addWidget(self._heading("Проверь готовый ролик", "Просмотри результат, сцены и субтитры перед экспортом."), 1)
        self.ready_badge = QLabel("●  ВИДЕО ГОТОВО")
        self.ready_badge.setObjectName("goodBadge")
        title_row.addWidget(self.ready_badge, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(title_row)
        content = QHBoxLayout()
        preview_card = self._card()
        preview_layout = QVBoxLayout(preview_card)
        preview_label = QLabel("ПРЕДПРОСМОТР  /  16:9  /  1080P")
        preview_label.setObjectName("eyebrow")
        preview_layout.addWidget(preview_label)
        self.poster = QLabel("Предпросмотр появится после сборки")
        self.poster.setObjectName("poster")
        self.poster.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.poster.setMinimumSize(360, 220)
        self.poster.setMaximumHeight(490)
        self.poster.setScaledContents(False)
        preview_layout.addWidget(self.poster, 1)
        controls = QHBoxLayout()
        self.play_video_button = QPushButton("Открыть видео")
        self.play_video_button.setObjectName("primary")
        self.play_video_button.clicked.connect(self.open_video)
        controls.addWidget(self.play_video_button)
        self.open_output_button = QPushButton("Открыть папку")
        self.open_output_button.clicked.connect(self.open_output_folder)
        controls.addWidget(self.open_output_button)
        controls.addStretch(1)
        preview_layout.addLayout(controls)
        content.addWidget(preview_card, 7)

        details = QVBoxLayout()
        scene_card = self._card()
        scene_layout = QVBoxLayout(scene_card)
        scene_head = QLabel("СЦЕНЫ")
        scene_head.setObjectName("eyebrow")
        scene_layout.addWidget(scene_head)
        self.review_scenes = QTableWidget(0, 2)
        self.review_scenes.setHorizontalHeaderLabels(["ГЛАВА", "МИН."])
        self.review_scenes.horizontalHeader().setStretchLastSection(True)
        self.review_scenes.verticalHeader().setVisible(False)
        self.review_scenes.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.review_scenes.setMinimumHeight(240)
        scene_layout.addWidget(self.review_scenes)
        details.addWidget(scene_card)
        captions = self._card()
        captions_layout = QVBoxLayout(captions)
        cap_heading = QLabel("СУБТИТРЫ")
        cap_heading.setObjectName("eyebrow")
        captions_layout.addWidget(cap_heading)
        self.caption_preview = QPlainTextEdit()
        self.caption_preview.setReadOnly(True)
        self.caption_preview.setMaximumHeight(125)
        captions_layout.addWidget(self.caption_preview)
        details.addWidget(captions)
        content.addLayout(details, 4)
        layout.addLayout(content)
        footer = QHBoxLayout()
        footer.addWidget(QLabel("Субтитры встроены в MP4 и отдельно сохранены в SRT."), 1)
        next_button = QPushButton("Перейти к экспорту →")
        next_button.setObjectName("primary")
        next_button.clicked.connect(self.open_export)
        footer.addWidget(next_button)
        layout.addLayout(footer)
        return page

    def _export_page(self) -> QWidget:
        page, layout = self._scroll_page()
        layout.addWidget(self._heading("Экспорт готового фильма", "Проверь материалы проекта и сохрани видео на компьютер."))
        content = QHBoxLayout()
        metadata = self._card()
        meta_layout = QVBoxLayout(metadata)
        meta_top = QHBoxLayout()
        meta_title = QLabel("МЕТАДАННЫЕ ПРОЕКТА")
        meta_title.setObjectName("sectionTitle")
        meta_top.addWidget(meta_title)
        meta_top.addStretch(1)
        generated = QLabel("ИЗ ТВОЕГО СЦЕНАРИЯ")
        generated.setObjectName("badge")
        meta_top.addWidget(generated)
        meta_layout.addLayout(meta_top)
        meta_layout.addWidget(QLabel("Название"))
        self.metadata_title = QLineEdit()
        meta_layout.addWidget(self.metadata_title)
        meta_layout.addWidget(QLabel("Описание и источники"))
        self.metadata_description = QPlainTextEdit()
        self.metadata_description.setMinimumHeight(260)
        meta_layout.addWidget(self.metadata_description)
        meta_layout.addWidget(QLabel("Теги через запятую"))
        self.metadata_tags = QLineEdit()
        meta_layout.addWidget(self.metadata_tags)
        save_meta = QPushButton("Сохранить метаданные")
        save_meta.clicked.connect(self.save_metadata)
        meta_layout.addWidget(save_meta, alignment=Qt.AlignmentFlag.AlignRight)
        content.addWidget(metadata, 7)

        side = QVBoxLayout()
        thumb = self._card()
        thumb_layout = QVBoxLayout(thumb)
        thumb_label = QLabel("ОБЛОЖКА")
        thumb_label.setObjectName("eyebrow")
        thumb_layout.addWidget(thumb_label)
        self.thumbnail_preview = QLabel("Превью")
        self.thumbnail_preview.setObjectName("thumbnail")
        self.thumbnail_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumbnail_preview.setMinimumSize(300, 170)
        thumb_layout.addWidget(self.thumbnail_preview)
        self.thumbnail_prompt = QLabel("Подсказка для превью появится из script.json.")
        self.thumbnail_prompt.setObjectName("muted")
        self.thumbnail_prompt.setWordWrap(True)
        thumb_layout.addWidget(self.thumbnail_prompt)
        side.addWidget(thumb)
        files = self._card()
        files_layout = QVBoxLayout(files)
        files_layout.addWidget(QLabel("ФАЙЛЫ ПРОЕКТА"))
        for name in ["final.mp4", "subtitles.srt", "credits.csv", "metadata.json"]:
            line = QHBoxLayout()
            line.addWidget(QLabel(name), 1)
            button = QPushButton("Открыть")
            button.clicked.connect(lambda checked=False, filename=name: self.open_output_file(filename))
            line.addWidget(button)
            files_layout.addLayout(line)
        side.addWidget(files)
        export_actions = self._card()
        actions_layout = QVBoxLayout(export_actions)
        actions_title = QLabel("ЛОКАЛЬНЫЙ ЭКСПОРТ")
        actions_title.setObjectName("sectionTitle")
        actions_layout.addWidget(actions_title)
        actions_hint = QLabel("Сохрани фильм на компьютер или собери ZIP-комплект со всеми файлами проекта.")
        actions_hint.setObjectName("muted")
        actions_hint.setWordWrap(True)
        actions_layout.addWidget(actions_hint)
        self.save_video_button = QPushButton("↓   Сохранить видео как…")
        self.save_video_button.setObjectName("primary")
        self.save_video_button.clicked.connect(self.save_video_as)
        actions_layout.addWidget(self.save_video_button)
        self.export_bundle_button = QPushButton("Собрать ZIP-комплект проекта")
        self.export_bundle_button.clicked.connect(self.export_project_bundle)
        actions_layout.addWidget(self.export_bundle_button)
        side.addWidget(export_actions)
        content.addLayout(side, 4)
        layout.addLayout(content)
        self.export_status = QLabel("Фильм хранится на компьютере. Выбери «Сохранить видео как…», чтобы скопировать его в нужное место.")
        self.export_status.setObjectName("muted")
        layout.addWidget(self.export_status)
        return page

    @staticmethod
    def _heading(title: str, subtitle: str) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 4)
        title_label = QLabel(title)
        title_label.setObjectName("pageTitle")
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("muted")
        layout.addWidget(title_label)
        layout.addWidget(subtitle_label)
        return box

    @staticmethod
    def _card() -> QFrame:
        frame = QFrame()
        frame.setObjectName("card")
        return frame

    def _stat_card(self, value: str, label: str) -> QFrame:
        frame = self._card()
        layout = QVBoxLayout(frame)
        big = QLabel(value)
        big.setObjectName("statValue")
        small = QLabel(label)
        small.setObjectName("muted")
        layout.addWidget(big)
        layout.addWidget(small)
        frame.value_label = big
        return frame

    @staticmethod
    def _file_row(edit: QLineEdit, callback, file_filter: str) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(edit, 1)
        button = QPushButton("Обзор…")
        button.clicked.connect(callback)
        layout.addWidget(button)
        return row

    def _apply_style(self) -> None:
        self.setStyleSheet(f"""
            QWidget {{ background:transparent; color:#eef0f6; font:10pt 'Segoe UI'; }}
            QMainWindow {{ background:#0d0f14; }}
            #sidebar {{ background:#111219; border-right:1px solid #252731; }}
            #brand {{ background:transparent; color:white; font-size:15pt; font-weight:700; padding:3px 0 14px; }}
            #eyebrow {{ color:#9b9daf; font-size:8pt; font-weight:700; letter-spacing:1px; }}
            #sidebar #eyebrow {{ padding:8px 6px 6px; }}
            QPushButton#nav {{ text-align:left; background:transparent; border:0; color:#aeb0bf; padding:12px 13px; border-radius:8px; }}
            QPushButton#nav:hover, QPushButton#nav[selected="true"] {{ color:white; background:#272034; }}
            QPushButton#profile {{ background:#302548; color:#e8dcff; border:1px solid #51406f; border-radius:21px; padding:2px; font-weight:700; }}
            QPushButton#profileLogout {{ background:transparent; color:#b9b7c5; border:0; padding:8px; }}
            #sideCard {{ background:#191a22; border:1px solid #2a2c37; border-radius:10px; padding:9px; }}
            #sideTitle {{ font-size:11pt; font-weight:700; }}
            #sideMuted {{ color:#9295a6; font-size:8pt; }}
            #main {{ background:#0d0f14; }}
            #topbar {{ background:#101117; border-bottom:1px solid #252731; }}
            #stepper {{ background:#13141b; border-bottom:1px solid #252731; }}
            QPushButton#step {{ background:transparent; border:0; color:#8f91a0; padding:8px; }}
            QPushButton#step[selected="true"] {{ color:white; font-weight:700; }}
            #pageTitle {{ font-size:22pt; font-weight:700; color:#f3f3f8; }}
            #sectionTitle {{ font-size:12pt; font-weight:700; color:#f0f0f6; }}
            #statValue {{ font-size:20pt; font-weight:700; }}
            #muted {{ color:#999bab; }}
            #smallHint {{ color:#b3a2ff; background:#201b2e; border-radius:8px; padding:12px; }}
            #card {{ background:#191a21; border:1px solid #2a2c36; border-radius:11px; padding:13px; }}
            QLineEdit, QPlainTextEdit, QSpinBox, QComboBox {{ background:#111219; color:#ececf3; border:1px solid #30323e; border-radius:7px; padding:9px; selection-background-color:{ACCENT}; }}
            QComboBox::drop-down {{ border:0; width:24px; }}
            QTableWidget {{ background:#15161d; alternate-background-color:#191a22; border:1px solid #2b2d38; border-radius:8px; gridline-color:#292b35; selection-background-color:#352650; selection-color:white; }}
            QHeaderView::section {{ background:#17181f; color:#a5a7b6; border:0; border-bottom:1px solid #2b2d38; padding:9px; font-size:8pt; font-weight:700; }}
            QPushButton {{ background:#202129; border:1px solid #343642; border-radius:7px; padding:9px 13px; color:#e5e5ed; }}
            QPushButton:hover {{ background:#2a2b35; border-color:#4a4c5a; }}
            QPushButton:disabled {{ color:#686a77; background:#1b1c23; }}
            QPushButton#primary {{ background:{ACCENT}; color:white; border:0; font-weight:700; padding:12px 18px; }}
            QPushButton#primary:hover {{ background:#9c76ff; }}
            #badge {{ color:#c3a9ff; background:#302444; border-radius:10px; padding:6px 9px; font-size:8pt; font-weight:700; }}
            #good {{ color:#7fe0ba; font-size:9pt; }}
            #goodBadge {{ color:#8be0bd; background:#17352c; border-radius:10px; padding:7px 10px; font-size:8pt; font-weight:700; }}
            #privateBadge {{ color:#b9a0ff; background:#2b2140; border-radius:9px; padding:5px 9px; font-size:8pt; font-weight:700; }}
            #progressIcon {{ color:{ACCENT}; font-size:38pt; padding:6px 16px; }}
            QProgressBar {{ background:#292a33; border:0; border-radius:5px; min-height:12px; text-align:center; color:white; }}
            QProgressBar::chunk {{ background:{ACCENT}; border-radius:5px; }}
            #poster {{ background:#101117; border:1px solid #30323d; border-radius:8px; color:#9092a1; }}
            #thumbnail {{ background:#101117; border:1px solid #30323d; border-radius:8px; color:#9092a1; }}
            QScrollArea {{ border:0; }}
        """)

    def show_step(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        self.breadcrumb.setText(f"Рабочее пространство   ›   {['Сценарий','Генерация','Проверка','Экспорт'][index]}")
        for i, button in enumerate(self.step_buttons):
            button.setProperty("selected", "true" if index == i else "false")
            button.style().unpolish(button)
            button.style().polish(button)
        for i, button in enumerate(self.nav_buttons):
            selected = (i < 2 and index == 0) or (i == 2 and index == 1) or (i == 3 and index == 2) or (i == 4 and index == 3)
            button.setProperty("selected", "true" if selected else "false")
            button.style().unpolish(button)
            button.style().polish(button)

    def _update_profile_button(self) -> None:
        first = self.profile_values.get("first_name", "")
        last = self.profile_values.get("last_name", "")
        initials = (first[:1] + last[:1]).upper()
        avatar = self.profile_values.get("avatar_data", "")
        if avatar:
            try:
                pixmap = QPixmap()
                pixmap.loadFromData(base64.b64decode(avatar))
                if not pixmap.isNull():
                    self.profile_button.setText("")
                    self.profile_button.setIcon(QIcon(circular_avatar(pixmap, 128)))
                    self.profile_button.setIconSize(QSize(34, 34))
                    self.profile_button.setToolTip("Мой профиль · " + " ".join(part for part in (first, last) if part))
                    return
            except Exception:
                pass
        self.profile_button.setIcon(QIcon())
        self.profile_button.setText(initials or "◉")
        self.profile_button.setToolTip("Мой профиль · " + (" ".join(part for part in (first, last) if part) or (self.cloud_client.email if self.cloud_client else "")))

    def open_profile(self) -> None:
        if not self.cloud_client or not self.cloud_client.session:
            QMessageBox.information(self, "Профиль", "Сначала войди в аккаунт.")
            return
        dialog = ProfileDialog(self.cloud_client, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.profile_values = {
                "first_name": dialog.first_name.text().strip(),
                "last_name": dialog.last_name.text().strip(),
                "avatar_data": dialog.avatar_data,
            }
            self._update_profile_button()

    def change_account(self) -> None:
        if self.cloud_client:
            try:
                self.cloud_client.sign_out()
            except Exception as exc:
                QMessageBox.warning(self, "Выход", cloud_error_text(exc))
        gate = StartupLoginDialog(self.settings)
        if gate.exec() == QDialog.DialogCode.Accepted and gate.client:
            self.cloud_client = gate.client
            self.profile_values = {}
            self._update_profile_button()
            self._check_admin_role()
        else:
            self.close()

    def _restore_recent_files(self) -> None:
        script = self.settings.value("script_path", "")
        home = Path.home()
        config_candidates = [ensure_default_user_config()]
        script_candidates = [
            Path(script) if script else None,
            home / "Desktop" / "unmapped_earth" / "config.yaml" / "script.json",
            Path.cwd() / "script.json",
        ]
        for path in config_candidates:
            if path and path.is_file():
                self.config_path = path
                self.config_edit.setText(str(path))
                break
        for path in script_candidates:
            if path and path.is_file():
                self.load_script(path, show_error=False)
                break
        engine = self.settings.value("voice_engine", "edge_tts")
        if engine:
            idx = self.voice_engine.findData(engine)
            if idx >= 0:
                self.voice_engine.setCurrentIndex(idx)
        voice = self.settings.value("voice_name", "ru-RU-SvetlanaNeural")
        idx = self.voice_name.findData(voice)
        if idx >= 0:
            self.voice_name.setCurrentIndex(idx)
        if self.settings.contains("voice_speed"):
            self.voice_speed.setValue(int(self.settings.value("voice_speed", 125)))
        elif self.scenes:
            words = sum(len(scene["narration"].split()) for scene in self.scenes)
            self.voice_speed.setValue(max(80, min(130, round(words / (140 * 20) * 100))))
        self._update_project_state()
        self._update_voice_status()
        self._update_voice_controls()

    def choose_script(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать существующий сценарий", str(Path.home()), "JSON (*.json)")
        if path:
            self.load_script(Path(path))

    def create_new_script(self) -> None:
        title, accepted = QInputDialog.getText(self, "Новый сценарий", "Название фильма:")
        title = title.strip()
        if not accepted or not title:
            return
        scripts_dir = output_directory(self.config_path) / "scripts"
        try:
            scripts_dir.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r"[^\w.-]+", "_", title, flags=re.UNICODE).strip("._") or "scenario"
            path = scripts_dir / f"{slug}.json"
            suffix = 2
            while path.exists():
                path = scripts_dir / f"{slug}_{suffix}.json"
                suffix += 1
        except OSError as exc:
            QMessageBox.critical(self, "Не удалось создать сценарий", str(exc))
            return
        self.script_path = path
        self.script_edit.setText(str(path))
        self.scenes = []
        self.script_meta = {"title": title}
        self.settings.setValue("script_path", str(path))
        self.refresh_table()
        self._update_project_state()
        self.save_state.setText("●  Новый сценарий")
        self.add_scene(initial=True)

    def open_scenario_generator(self) -> None:
        speed = int(self.voice_speed.value()) if hasattr(self, "voice_speed") else 100
        dialog = ScenarioGeneratorDialog(self, speed)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.generated_scenes:
            return
        scenes = dialog.generated_scenes
        title = str(scenes[0].get("title") or "Новый сценарий")
        scripts_dir = output_directory(self.config_path) / "scripts"
        try:
            scripts_dir.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r"[^\w.-]+", "_", title, flags=re.UNICODE).strip("._") or "scenario"
            path = scripts_dir / f"{slug}.json"
            suffix = 2
            while path.exists():
                path = scripts_dir / f"{slug}_{suffix}.json"
                suffix += 1
            temporary = path.with_suffix(".json.part")
            temporary.write_text(json.dumps(scenes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(path)
        except OSError as exc:
            QMessageBox.critical(self, "Не удалось сохранить сценарий", str(exc))
            return
        self.load_script(path)
        self.save_state.setText("●  Черновик сценария открыт")
        self.show_step(0)

    @staticmethod
    def _make_button(text: str, callback) -> QPushButton:
        button = QPushButton(text)
        button.clicked.connect(callback)
        return button

    def load_script(self, path: Path, show_error: bool = True) -> None:
        try:
            self.scenes = parse_script(path)
            self.script_path = path
            self.script_edit.setText(str(path))
            self.script_meta = {key: self.scenes[0][key] for key in (
                "title", "description", "sources", "thumbnail_prompt", "language", "draft_note"
            ) if key in self.scenes[0]}
            self.settings.setValue("script_path", str(path))
            self.refresh_table()
            self._update_project_state()
        except Exception as exc:
            if show_error:
                QMessageBox.critical(self, "Не удалось открыть сценарий", str(exc))

    def choose_config(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать существующий config.yaml", str(Path.home()), "YAML (*.yaml *.yml)")
        if path:
            self.config_path = Path(path)
            self.config_edit.setText(path)
            self.settings.setValue("config_path", path)
            self._update_project_state()
            self._update_voice_status()

    def refresh_table(self) -> None:
        if not hasattr(self, "table"):
            return
        query = self.search.text().casefold() if hasattr(self, "search") else ""
        visible = [(i, scene) for i, scene in enumerate(self.scenes)
                   if query in " ".join([str(scene.get("chapter_title", "")), str(scene.get("id", "")),
                                         str(scene.get("narration", "")), " ".join(scene["search_keywords"])]).casefold()]
        self.table.setRowCount(len(visible))
        for row, (index, scene) in enumerate(visible):
            values = [str(index + 1), scene.get("chapter_title", scene["id"]),
                      " · ".join(scene["search_keywords"]), f"{scene['min_duration_sec']} с"]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, index)
                self.table.setItem(row, col, item)
        self.table.resizeRowsToContents()
        self._refresh_stats()
        if visible and self.table.currentRow() < 0:
            self.table.selectRow(0)
        elif not visible:
            self.narration_preview.clear()

    def _selected_scene_index(self) -> int | None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def show_selected_scene(self) -> None:
        index = self._selected_scene_index()
        if index is not None:
            self.narration_preview.setPlainText(self.scenes[index]["narration"])

    def analyze_script_readiness(self) -> None:
        """Run the local ML classifier and show an explainable improvement ranking."""
        if not self.scenes:
            self.audit_result.setText("Добавь сцены, чтобы проверить сценарий.")
            return
        speed = self.voice_speed.value() / 100 if hasattr(self, "voice_speed") else 1.0
        result = analyze_script(self.scenes, self.script_meta.get("sources", []), speed)
        score = round(result["probability"] * 100)
        basis = ", ".join(f"{name} {value:.2f}" for name, value in result["explanation"])
        ranking = "; ".join(f"{name} ({value:.1f})" for name, value in result["recommendations"])
        checks = ", ".join(f"{name}: {value:.0%}" for name, value in demo_checks())
        self.audit_result.setText(
            f"ML-классификатор готовности: {score}%. Вклад признаков: {basis}. "
            f"Рейтинг доработок по взвешенной сумме: {ranking}. "
            f"3 демонстрационные проверки: {checks}. Модель обучена на небольшом наборе экспертных примеров, "
            "показывает ориентир, а не проверяет достоверность фактов."
        )

    def open_admin_console(self) -> None:
        if not self.cloud_client or not self.cloud_client.session or not self.admin_button.isVisible():
            return
        dialog = AdminConsoleDialog(self.cloud_client, self)
        dialog.exec()

    def _check_admin_role(self) -> None:
        if not self.cloud_client or not self.cloud_client.session:
            self.admin_button.setVisible(False)
            return
        self.admin_button.setVisible(False)
        self._admin_role_worker = AdminRoleWorker(self.cloud_client, self)
        self._admin_role_worker.checked.connect(self._admin_role_checked)
        self._admin_role_worker.start()

    def _admin_role_checked(self, allowed: bool, message: str) -> None:
        self.admin_button.setVisible(allowed)
        if message:
            self.save_state.setToolTip(
                "\u041d\u0435 \u0443\u0434\u0430\u043b\u043e\u0441\u044c \u043f\u0440\u043e\u0432\u0435\u0440\u0438\u0442\u044c "
                "\u043f\u0440\u0430\u0432\u0430 \u0430\u0434\u043c\u0438\u043d\u0438\u0441\u0442\u0440\u0430\u0442\u043e\u0440\u0430: " + message
            )

    def _refresh_stats(self) -> None:
        count = len(self.scenes)
        words = sum(len(scene["narration"].split()) for scene in self.scenes)
        speed = self.voice_speed.value() / 100 if hasattr(self, "voice_speed") else 1.25
        estimate = round(words / (140 * speed)) if words else 0
        self.stat_scenes.value_label.setText(f"{count:02d}")
        self.stat_words.value_label.setText(f"{words:,}".replace(",", " "))
        runtime = f"{estimate} мин" if estimate else "—"
        self.stat_runtime.value_label.setText(runtime)
        self.stat_runtime.value_label.setStyleSheet("color:#7fe0ba" if 15 <= estimate <= 20 else "color:#f2bc68")
        if self.scenes:
            self.aspect.setText(f"≈ {estimate:02d}:00  /  16:9  /  Full HD")

    def _update_project_state(self) -> None:
        title = str(self.script_meta.get("title") or (self.script_path.stem if self.script_path else "Новый документальный фильм"))
        self.side_title.setText(title)
        files = []
        if self.script_path:
            files.append(self.script_path.name)
        if self.config_path:
            files.append(self.config_path.name)
        self.side_status.setText("\n".join(files) if files else "Выбери сценарий и настройки")
        if self.config_path and self.config_path.is_file():
            try:
                import yaml
                cfg = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
                providers = [name for key, name in [("pexels_api_key", "Pexels"), ("pixabay_api_key", "Pixabay"), ("coverr_api_key", "Coverr")]
                             if cfg.get(key) or os.environ.get({"Pexels":"PEXELS_API_KEY", "Pixabay":"PIXABAY_API_KEY", "Coverr":"COVERR_API_KEY"}[name])]
                self.provider_note.setText("Источники: " + (" · ".join(providers) if providers else "ключи не настроены"))
            except Exception:
                self.provider_note.setText("Источники видеоряда")

    def _validate_scene(self, scene: dict[str, Any], current: int | None = None) -> bool:
        if not scene["id"] or not scene["narration"]:
            QMessageBox.warning(self, "Проверь сцену", "Заполни ID и текст озвучки.")
            return False
        if not 2 <= len(scene["search_keywords"]) <= 4:
            QMessageBox.warning(self, "Проверь ключевые слова", "Нужно указать от 2 до 4 слов на английском.")
            return False
        if any(i != current and item["id"] == scene["id"] for i, item in enumerate(self.scenes)):
            QMessageBox.warning(self, "Повторяющийся ID", "У каждой сцены должен быть уникальный ID.")
            return False
        return True

    def add_scene(self, initial: bool = False) -> None:
        if not self._ensure_script():
            return
        defaults = None
        if initial:
            defaults = {
                "id": f"scene_{len(self.scenes) + 1:02d}",
                "chapter_title": self.script_meta.get("title", ""),
            }
        dialog = SceneDialog(defaults, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            scene = dialog.value()
            if self._validate_scene(scene):
                self.scenes.append(scene)
                self._save_script()

    def edit_scene(self) -> None:
        index = self._selected_scene_index()
        if index is None:
            QMessageBox.information(self, "Сцена не выбрана", "Сначала выбери сцену в таблице.")
            return
        dialog = SceneDialog(self.scenes[index], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            scene = dialog.value()
            if self._validate_scene(scene, index):
                if index == 0:
                    for key, value in self.script_meta.items():
                        scene.setdefault(key, value)
                self.scenes[index] = scene
                self._save_script()

    def delete_scene(self) -> None:
        index = self._selected_scene_index()
        if index is None:
            QMessageBox.information(self, "Сцена не выбрана", "Сначала выбери сцену в таблице.")
            return
        if len(self.scenes) <= 1:
            QMessageBox.warning(self, "Нужна хотя бы одна сцена", "Оставь в сценарии хотя бы одну сцену.")
            return
        if QMessageBox.question(self, "Удалить сцену", "Удалить выбранную сцену из существующего script.json?") == QMessageBox.StandardButton.Yes:
            del self.scenes[index]
            self._save_script()

    def _ensure_script(self) -> bool:
        if self.script_path:
            return True
        QMessageBox.information(self, "Сначала открой сценарий", "Выбери существующий script.json.")
        return False

    def _save_script(self) -> None:
        if not self.script_path or not self.scenes:
            return
        try:
            for key, value in self.script_meta.items():
                self.scenes[0].setdefault(key, value)
            self.script_path.write_text(json.dumps(self.scenes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.refresh_table()
            self._update_project_state()
            self.save_state.setText("●  Script сохранён")
        except OSError as exc:
            QMessageBox.critical(self, "Ошибка сохранения сценария", str(exc))

    def _voice_options(self) -> dict[str, Any]:
        engine = self.voice_engine.currentData()
        options: dict[str, Any] = {"engine": engine, "voice": self.voice_name.currentData(),
                                   "speed": self.voice_speed.value() / 100.0}
        if self.config_path and self.config_path.is_file():
            try:
                import yaml
                config = yaml.safe_load(self.config_path.read_text(encoding="utf-8-sig")) or {}
                current = config.get("voice", {}) or {}
                options.update({k: v for k, v in current.items() if k not in options})
                if current.get("kokoro_model"):
                    options["kokoro_model"] = current["kokoro_model"]
                if current.get("kokoro_voices"):
                    options["kokoro_voices"] = current["kokoro_voices"]
                for key in ("piper_model", "kokoro_model", "kokoro_voices", "model", "voices"):
                    if options.get(key):
                        model_path = Path(str(options[key])).expanduser()
                        if not model_path.is_absolute():
                            options[key] = str((self.config_path.resolve().parent / model_path).resolve())
            except Exception:
                pass
        model_dir = self.model_directory()
        model_dirs = [
            resource_directory() / "output" / ".cache" / "models" / "kokoro",
            application_directory() / "output" / ".cache" / "models" / "kokoro",
        ]
        for key, filename in (("kokoro_model", "kokoro-v1.0.int8.onnx"),
                              ("kokoro_voices", "voices-v1.0.bin")):
            configured = Path(str(options.get(key, ""))) if options.get(key) else None
            if configured is None or not configured.is_file():
                packaged = next((directory / filename for directory in model_dirs
                                 if (directory / filename).is_file()), None)
                options[key] = str(packaged if packaged is not None else model_dir / filename)
        return options

    def model_directory(self) -> Path:
        root = output_directory(self.config_path) if self.config_path else application_directory() / "output"
        return root / ".cache" / "models" / "kokoro"

    def _update_voice_status(self) -> None:
        voice = self._voice_options()
        model_path = Path(str(voice.get("kokoro_model", "")))
        voices_path = Path(str(voice.get("kokoro_voices", "")))
        installed = model_path.is_file() and voices_path.is_file()
        if installed and importlib.util.find_spec("kokoro_onnx"):
            self.voice_status.setText("Kokoro готов: естественная озвучка работает локально.")
            self.download_voice_button.setText("Kokoro установлен")
            self.download_voice_button.setEnabled(False)
        elif installed:
            self.voice_status.setText("Модель Kokoro скачана. Установи обновлённые зависимости приложения.")
        else:
            self.voice_status.setText("Для естественного локального голоса нажми «Скачать Kokoro».")

    def _update_voice_controls(self) -> None:
        engine = self.voice_engine.currentData()
        saved_voice = self.settings.value("voice_name_" + str(engine), None)
        self.voice_name.blockSignals(True)
        self.voice_name.clear()
        if engine == "edge_tts":
            self.voice_name.addItem("Дмитрий · мужской, документальный", "ru-RU-DmitryNeural")
            self.voice_name.addItem("Светлана · женский, спокойный", "ru-RU-SvetlanaNeural")
            default_voice = saved_voice or "ru-RU-SvetlanaNeural"
            self.voice_name_label.setText("Русский голос")
        else:
            self.voice_name.addItem("Michael · мужской, спокойный", "am_michael")
            self.voice_name.addItem("Adam · мужской, выразительный", "am_adam")
            self.voice_name.addItem("George · британский, низкий", "bm_george")
            self.voice_name.addItem("Sarah · женский, спокойный", "af_sarah")
            self.voice_name.addItem("Bella · женский, мягкий", "af_bella")
            default_voice = saved_voice or self.settings.value("voice_name", "am_michael")
            self.voice_name_label.setText("Голос Kokoro")
        self.voice_name.setCurrentIndex(max(0, self.voice_name.findData(default_voice)))
        self.voice_name.blockSignals(False)
        saved_speed = self.settings.value("voice_speed_" + str(engine), None)
        if engine == "edge_tts" and saved_speed is not None and int(saved_speed) > 110:
            saved_speed = 100
            self.settings.setValue("voice_speed_edge_tts", saved_speed)
        if saved_speed is not None:
            self.voice_speed.setValue(int(saved_speed))
        elif engine == "edge_tts":
            self.voice_speed.setValue(100)
        self.voice_name.setEnabled(engine in ("kokoro", "edge_tts"))
        self.voice_speed.setEnabled(engine in ("kokoro", "edge_tts"))
        self.download_voice_button.setVisible(engine == "kokoro")
        if engine == "edge_tts":
            self.voice_status.setText(
                "Русская нейросетевая озвучка Edge. Если сервис временно не вернёт звук, сборка продолжится на gTTS; выбери голос и нажми «Пример голоса»."
            )
        elif engine != "kokoro":
            self.voice_status.setText("Голос и темп задаются моделью из config.yaml.")
        else:
            self._update_voice_status()

    def _save_voice_choice(self) -> None:
        if hasattr(self, "voice_engine") and self.voice_engine.currentData():
            self.settings.setValue("voice_name_" + str(self.voice_engine.currentData()),
                                   self.voice_name.currentData())

    def _save_voice_speed(self) -> None:
        if hasattr(self, "voice_engine") and self.voice_engine.currentData():
            self.settings.setValue("voice_speed_" + str(self.voice_engine.currentData()),
                                   self.voice_speed.value())

    def preview_voice(self) -> None:
        if self.worker and self.worker.isRunning():
            return
        if not self.config_path:
            QMessageBox.warning(self, "Нужны настройки", "Сначала выбери существующий config.yaml.")
            return
        voice = self._voice_options()
        narration_is_russian = (
            str(self.script_meta.get("language", "")).lower().startswith("ru")
            or any(re.search(r"[А-Яа-яЁё]", str(scene.get("narration", ""))) for scene in self.scenes)
        )
        if narration_is_russian and voice.get("engine") in {"kokoro", "auto"}:
            self.voice_engine.setCurrentIndex(self.voice_engine.findData("edge_tts"))
            voice = self._voice_options()
            self.voice_status.setText("Для русского текста выбран русский нейроголос.")
        self.voice_status.setText("Готовлю короткий пример озвучки…")
        self.preview_voice_button.setEnabled(False)
        self.worker = Worker("preview", self.config_path, voice=voice)
        self.worker.succeeded.connect(self._preview_ready)
        self.worker.failed.connect(self._worker_failed)
        self.worker.start()

    def _provider_api_key_overrides(self) -> dict[str, str]:
        key = os.environ.get("PIXABAY_API_KEY", "").strip()
        config_candidates = [self.config_path, application_directory() / "config.yaml"]
        for config_path in config_candidates:
            if key or not config_path or not config_path.is_file():
                continue
            try:
                import yaml
                config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
                key = str(config.get("pixabay_api_key", "")).strip()
            except Exception:
                continue
        # Keep using a key that was saved in this Windows account before the
        # credential field was removed from the interface.
        if self.cloud_client and self.cloud_client.session:
            key = key or get_provider_api_key(self.cloud_client.user_id, "pixabay").strip()
        return {"pexels_api_key": "", "pixabay_api_key": key, "coverr_api_key": ""}

    def _preview_ready(self, path: str) -> None:
        self.preview_voice_button.setEnabled(True)
        self.voice_status.setText("Пример готов. Открываю аудиофайл в системном проигрывателе.")
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def download_voice(self) -> None:
        if self.worker and self.worker.isRunning():
            return
        self.download_voice_button.setEnabled(False)
        self.voice_status.setText("Скачивается бесплатная локальная модель Kokoro (около 140 МБ).")
        self.worker = ModelWorker(self.model_directory())
        self.worker.progress.connect(self._model_progress)
        self.worker.succeeded.connect(self._model_ready)
        self.worker.failed.connect(self._model_failed)
        self.worker.start()

    def _model_progress(self, value: int, message: str) -> None:
        self.voice_status.setText(message)

    def _model_ready(self, model: str, voices: str) -> None:
        self.download_voice_button.setEnabled(True)
        self.voice_engine.setCurrentIndex(self.voice_engine.findData("kokoro"))
        self.voice_status.setText("Готово: Kokoro работает локально. Выбери голос и проверь пример.")
        self.download_voice_button.setText("Kokoro установлен")
        self.download_voice_button.setEnabled(False)
        self.settings.setValue("voice_engine", "kokoro")
        self._append_log(f"Локальный голос скачан: {Path(model).parent}")

    def _model_failed(self, message: str) -> None:
        self.download_voice_button.setEnabled(True)
        self.voice_status.setText("Не удалось скачать голос.")
        QMessageBox.critical(self, "Ошибка загрузки голоса", message)

    def start_build(self) -> None:
        if not self.script_path or not self.config_path:
            QMessageBox.warning(self, "Не выбраны файлы", "Выбери существующие config.yaml и script.json.")
            return
        if self.worker and self.worker.isRunning():
            return
        try:
            api_keys = self._provider_api_key_overrides()
            needs_stock = any(not str(scene.get("video_path", "")).strip() for scene in self.scenes)
            if needs_stock and not api_keys.get("pixabay_api_key"):
                raise ValueError("В настройках приложения нет Pixabay API-ключа. Добавь его в config.yaml или задай переменную PIXABAY_API_KEY.")
            preflight_pipeline(self.config_path, self.script_path, api_keys)
        except Exception as exc:
            QMessageBox.critical(self, "Проверка перед сборкой", str(exc))
            return
        voice = self._voice_options()
        narration_is_russian = (
            str(self.script_meta.get("language", "")).lower().startswith("ru")
            or any(re.search(r"[А-Яа-яЁё]", str(scene.get("narration", ""))) for scene in self.scenes)
        )
        if narration_is_russian and voice.get("engine") in {"kokoro", "auto"}:
            # Kokoro voices bundled with this app are English-only. Switch to
            # the Russian neural voice before building and update the UI choice.
            self.voice_engine.setCurrentIndex(self.voice_engine.findData("edge_tts"))
            voice = self._voice_options()
            self.voice_status.setText("Русский текст: выбран русский нейроголос.")
        if voice.get("engine") == "kokoro":
            model_path = Path(str(voice.get("kokoro_model", "")))
            voices_path = Path(str(voice.get("kokoro_voices", "")))
            if not importlib.util.find_spec("kokoro_onnx"):
                QMessageBox.warning(self, "Не установлен Kokoro", "Установи зависимости проекта командой pip install -r requirements.txt.")
                return
            if not model_path.is_file() or not voices_path.is_file():
                QMessageBox.warning(self, "Сначала скачай голос", "Нажми «Скачать Kokoro» в панели озвучки, затем снова запусти сборку.")
                return
        self.settings.setValue("voice_engine", self.voice_engine.currentData())
        self.settings.setValue("voice_name", self.voice_name.currentData())
        self.settings.setValue("voice_speed", self.voice_speed.value())
        self.log.clear()
        if narration_is_russian:
            self._append_log("Русский текст: используется русский нейросетевой голос, а не английский Kokoro.")
        self.generation_progress.setValue(0)
        self.generation_title.setText("Сборка запущена")
        self.generation_badge.setText("В РАБОТЕ")
        self.generation_subtitle.setText("Видео и материалы проекта собираются локально на этом компьютере.")
        self.current_task.setText("Подготовка сцены…")
        self.review_button.setEnabled(False)
        self.build_button.setEnabled(False)
        self.show_step(1)
        self.worker = Worker("build", self.config_path, self.script_path, voice, api_keys)
        self.worker.log.connect(self._append_log)
        self.worker.progress.connect(self._update_progress)
        self.worker.succeeded.connect(self._build_succeeded)
        self.worker.failed.connect(self._worker_failed)
        self.worker.start()

    def _update_progress(self, message: str, value: int) -> None:
        self.generation_title.setText("Собираем ваш фильм")
        self.current_task.setText(message)
        self.generation_progress.setValue(max(0, min(100, value)))
        self._append_log(message)

    def _append_log(self, line: str) -> None:
        if line:
            self.log.appendPlainText(line)
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def _build_succeeded(self, message: str) -> None:
        self.build_button.setEnabled(True)
        self.generation_progress.setValue(100)
        self.generation_title.setText("Ваш фильм готов")
        self.generation_badge.setText("ГОТОВО")
        self.current_task.setText(message)
        self.review_button.setEnabled(True)
        self._append_log(message)
        self._refresh_output()

    def _worker_failed(self, message: str) -> None:
        self.preview_voice_button.setEnabled(True)
        self.build_button.setEnabled(True)
        if isinstance(self.worker, Worker) and self.worker.operation == "preview":
            self.voice_status.setText("Не удалось создать пример озвучки.")
        else:
            self.generation_title.setText("Сборка остановлена")
            self.generation_badge.setText("ОШИБКА")
            self.current_task.setText(message)
            self._append_log("Ошибка: " + message)
        QMessageBox.critical(self, "Операция не завершена", message)

    def open_review(self) -> None:
        self._refresh_output()
        self.show_step(2)

    def open_export(self) -> None:
        self.load_metadata()
        self.show_step(3)

    def _refresh_output(self) -> None:
        if not self.config_path:
            return
        self.output_path = output_directory(self.config_path)
        video = self.output_path / "final.mp4"
        poster = self.output_path / ".cache" / "preview.jpg"
        if video.is_file():
            if not poster.exists() or poster.stat().st_mtime < video.stat().st_mtime:
                poster.parent.mkdir(parents=True, exist_ok=True)
                try:
                    import subprocess
                    subprocess.run([ffmpeg_binary(), "-y", "-ss", "00:00:02", "-i", str(video),
                                    "-frames:v", "1", "-q:v", "3", str(poster)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                except Exception:
                    pass
        if poster.is_file():
            pixmap = QPixmap(str(poster))
            self.poster.setPixmap(pixmap.scaled(self.poster.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))
            self.thumbnail_preview.setPixmap(pixmap.scaled(self.thumbnail_preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                           Qt.TransformationMode.SmoothTransformation))
        else:
            self.poster.setText("Видеокадр появится после сборки")
        self.review_scenes.setRowCount(len(self.scenes))
        for row, scene in enumerate(self.scenes):
            title = scene.get("chapter_title", scene["id"])
            self.review_scenes.setItem(row, 0, QTableWidgetItem(title))
            self.review_scenes.setItem(row, 1, QTableWidgetItem(f"≥ {scene['min_duration_sec']} с"))
        srt = self.output_path / "subtitles.srt"
        self.caption_preview.setPlainText(srt.read_text(encoding="utf-8")[:1000] if srt.exists() else "SRT появится после сборки.")
        self.load_metadata()

    def open_video(self) -> None:
        path = (self.output_path or Path.cwd() / "output") / "final.mp4"
        if path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.information(self, "Видео ещё не создано", "Сначала заверши сборку на шаге «Генерация».")

    def open_output_folder(self) -> None:
        path = self.output_path or (output_directory(self.config_path) if self.config_path else Path.cwd() / "output")
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def open_output_file(self, filename: str) -> None:
        folder = self.output_path or (output_directory(self.config_path) if self.config_path else Path.cwd() / "output")
        path = folder / filename
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.information(self, "Файл ещё не создан", f"Файл {filename} появится после сборки.")

    def load_metadata(self) -> None:
        if not self.config_path:
            return
        path = output_directory(self.config_path) / "metadata.json"
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.metadata_title.setText(data.get("title", ""))
            self.metadata_description.setPlainText(data.get("description", ""))
            self.metadata_tags.setText(", ".join(data.get("tags", [])))
            self.thumbnail_prompt.setText(data.get("suggested_thumbnail_prompt", ""))
        except (OSError, json.JSONDecodeError):
            self.export_status.setText("Не удалось прочитать metadata.json.")

    def save_metadata(self) -> None:
        if not self.config_path:
            return
        path = output_directory(self.config_path) / "metadata.json"
        if not path.exists():
            QMessageBox.information(self, "Сначала собери видео", "Метаданные появятся после сборки.")
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            data["title"] = self.metadata_title.text().strip()
            data["description"] = self.metadata_description.toPlainText().strip()
            data["tags"] = [tag.strip() for tag in self.metadata_tags.text().split(",") if tag.strip()]
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.export_status.setText("Метаданные сохранены в metadata.json.")
        except (OSError, json.JSONDecodeError) as exc:
            QMessageBox.critical(self, "Ошибка сохранения", str(exc))

    def save_video_as(self) -> None:
        if not self.config_path:
            return
        source = output_directory(self.config_path) / "final.mp4"
        if not source.is_file():
            QMessageBox.information(self, "Фильм ещё не готов", "Сначала собери видео на шаге «Генерация».")
            return
        destination, _ = QFileDialog.getSaveFileName(
            self, "Сохранить готовое видео", str(Path.home() / "Videos" / source.name), "Видео MP4 (*.mp4)"
        )
        if not destination:
            return
        target = Path(destination)
        if target.suffix.lower() != ".mp4":
            target = target.with_suffix(".mp4")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            self.export_status.setText(f"Видео сохранено: {target}")
            QMessageBox.information(self, "Экспорт завершён", f"Готовый MP4 сохранён здесь:\n{target}")
        except OSError as exc:
            QMessageBox.critical(self, "Не удалось сохранить видео", str(exc))

    def export_project_bundle(self) -> None:
        if not self.config_path:
            return
        output = output_directory(self.config_path)
        names = ["final.mp4", "subtitles.srt", "credits.csv", "metadata.json"]
        missing = [name for name in names if not (output / name).is_file()]
        if missing:
            QMessageBox.information(self, "Проект ещё не собран", "Сначала создай видео. Не найдены: " + ", ".join(missing))
            return
        destination, _ = QFileDialog.getSaveFileName(
            self, "Сохранить комплект проекта", str(Path.home() / "Videos" / "DeepFrame-Project.zip"), "ZIP (*.zip)"
        )
        if not destination:
            return
        target = Path(destination)
        if target.suffix.lower() != ".zip":
            target = target.with_suffix(".zip")
        try:
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
                for name in names:
                    archive.write(output / name, arcname=name)
                if self.script_path and self.script_path.is_file():
                    archive.write(self.script_path, arcname="script.json")
            self.export_status.setText(f"Комплект проекта сохранён: {target}")
            QMessageBox.information(self, "Комплект готов", f"ZIP с видео, субтитрами и файлами проекта сохранён здесь:\n{target}")
        except OSError as exc:
            QMessageBox.critical(self, "Не удалось создать комплект", str(exc))


def main() -> int:
    # Keep relative output/cache paths stable even when the GUI is launched from a shortcut.
    os.chdir(application_directory())
    app = QApplication(sys.argv)
    app.setApplicationName("DeepFrame Studio")
    app.setOrganizationName("Unmapped Earth")
    icon = resource_directory() / "assets" / "deepframe.ico"
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))
    if os.name == "nt":
        system_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        font_file = system_fonts / "segoeui.ttf"
        if font_file.is_file():
            font_id = QFontDatabase.addApplicationFont(str(font_file))
            families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
            app.setFont(QFont(families[0] if families else "Segoe UI", 10))
    settings = QSettings("UnmappedEarth", "AutoDocStudio")
    gate = StartupLoginDialog(settings)
    if gate.exec() != QDialog.DialogCode.Accepted or not gate.client:
        return 0
    window = AutoDocWindow(gate.client)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

