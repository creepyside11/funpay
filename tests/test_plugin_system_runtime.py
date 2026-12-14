"""Каталог исходников плагинов должен работать и при read-only рабочем каталоге."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from plugin_system import (
    RUNTIME_ROOT_ENV,
    PluginManager,
    PluginValidationError,
    resolve_runtime_root,
)


@pytest.fixture()
def readonly_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Рабочий каталог, в который процесс не может писать."""
    directory = tmp_path / "readonly"
    directory.mkdir()
    monkeypatch.chdir(directory)
    monkeypatch.delenv(RUNTIME_ROOT_ENV, raising=False)
    original = directory.stat().st_mode
    os.chmod(directory, 0o500)
    try:
        yield directory
    finally:
        os.chmod(directory, original)


def test_default_directory_is_used_when_writable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(RUNTIME_ROOT_ENV, raising=False)

    root = resolve_runtime_root()

    assert root == Path("plugins_runtime")
    assert root.is_dir()


def test_env_variable_overrides_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    custom = tmp_path / "custom-runtime"
    monkeypatch.setenv(RUNTIME_ROOT_ENV, str(custom))

    root = resolve_runtime_root()

    assert root == custom
    assert custom.is_dir()


def test_unwritable_env_variable_falls_back(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(RUNTIME_ROOT_ENV, "/proc/1/plugins-runtime")

    root = resolve_runtime_root()

    assert root == Path("plugins_runtime")
    assert os.access(root, os.W_OK)


def test_readonly_workdir_does_not_raise(readonly_dir):
    root = resolve_runtime_root()

    assert root != Path("plugins_runtime")
    probe = root / "probe.txt"
    probe.write_text("ok", encoding="utf-8")
    assert probe.read_text(encoding="utf-8") == "ok"
    probe.unlink()


def test_manager_installs_in_readonly_workdir(readonly_dir):
    manager = PluginManager(db=None, bot=None, telethon_service=None)

    assert os.access(manager.root, os.W_OK)

    path = manager._write_source(
        777, "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", "print('ok')"
    )
    assert path.is_file()
    assert path.read_text(encoding="utf-8") == "print('ok')"
    path.unlink()


def test_write_source_reports_unusable_directory(tmp_path, monkeypatch):
    manager = PluginManager(db=None, bot=None, telethon_service=None)
    blocker = tmp_path / "blocked"
    blocker.write_text("не каталог", encoding="utf-8")
    manager.root = blocker

    with pytest.raises(PluginValidationError) as error:
        manager._write_source(1, "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", "pass")

    message = str(error.value)
    assert RUNTIME_ROOT_ENV in message
    assert "исходник" in message
