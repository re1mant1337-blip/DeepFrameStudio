"""Ensure PySide6 uses Windows' ICU instead of PyInstaller's unrelated ICU."""
from __future__ import annotations

import os
import sys
from pathlib import Path


if getattr(sys, "frozen", False):
    bundle = Path(sys._MEIPASS)

    # PyInstaller can discover an unrelated icuuc.dll from another program on
    # the build machine's PATH (here, Poppler). Qt 6.12 needs ICU 78, whereas
    # that copy is an older ABI and prevents QtCore.pyd from loading. Windows
    # provides its compatible ICU in System32; let the normal loader find it.
    for name in ("icuuc.dll", "icudt78.dll", "icuin.dll"):
        bundled_icu = bundle / name
        if bundled_icu.is_file():
            try:
                bundled_icu.unlink()
            except OSError as exc:
                raise RuntimeError(
                    f"Cannot remove incompatible bundled ICU library {bundled_icu}: {exc}"
                ) from exc

    qt_dirs = [bundle / "PySide6", bundle / "shiboken6", bundle]
    handles = []
    for directory in qt_dirs:
        if directory.is_dir():
            os.environ["PATH"] = str(directory) + os.pathsep + os.environ.get("PATH", "")
            handles.append(os.add_dll_directory(str(directory)))

    # Keep AddDllDirectory registrations alive for the full process lifetime.
    sys._deepframe_dll_handles = handles
