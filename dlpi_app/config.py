"""Загрузка конфигурации DLPI из TOML-файла.

Приоритет источников: переменная окружения $DLPI_CONFIG, затем
/etc/dlpi.toml, затем dlpi.toml в каталоге проекта. Найденный файл
дополняется значениями по умолчанию из DEFAULTS.
"""

from __future__ import annotations

import os
from typing import Any

# Значения по умолчанию для всех ключей конфига.
DEFAULTS: dict[str, Any] = {
    "listen": "0.0.0.0",
    "port": 8080,
    "download_dir": "/mnt/usb/downloads",
    "db_path": "/var/lib/dlpi/jobs.db",
    "username": "",
    "password": "",
    "embed_metadata": True,
    "cookies_file": "",
    "yt_dlp_path": "",
}

# Корень проекта (каталог выше пакета dlpi_app).
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _config_paths() -> list[str]:
    """Возвращает пути к возможным файлам конфига в порядке приоритета.

    Returns:
        Список путей: из переменной окружения DLPI_CONFIG, системный
        /etc/dlpi.toml и локальный dlpi.toml рядом с проектом.
    """
    return [
        os.environ.get("DLPI_CONFIG", ""),
        "/etc/dlpi.toml",
        os.path.join(_ROOT, "dlpi.toml"),
    ]


def _parse_simple_toml(text: str) -> dict[str, Any]:
    """Минимальный парсер TOML для Python < 3.11 (без модуля tomllib).

    Поддерживает только плоские строки вида ``key = value``: строки в
    кавычках, true/false, целые числа, комментарии ``#``. Секции,
    массивы и вложенные таблицы намеренно не поддерживаются — конфиг
    DLPI плоский.

    Args:
        text: Полное содержимое файла конфигурации.

    Returns:
        Словарь «ключ → значение» с уже приведёнными типами.
    """
    data: dict[str, Any] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("["):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().strip('"').strip("'")
        value = value.strip()
        if value and value[0] not in "\"'":
            value = value.split("#", 1)[0].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif value.lower() == "true":
            value = True
        elif value.lower() == "false":
            value = False
        else:
            try:
                value = int(value)
            except ValueError:
                pass
        data[key] = value
    return data


def _load_raw(path: str) -> dict[str, Any]:
    """Читает TOML-файл как словарь без применения дефолтов.

    Args:
        path: Путь к файлу конфигурации.

    Returns:
        Сырые данные конфига. На Python >= 3.11 используется tomllib,
        на более старых — упрощённый парсер _parse_simple_toml.
    """
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        import tomllib

        return tomllib.loads(text)
    except ModuleNotFoundError:
        return _parse_simple_toml(text)


def find_config_path() -> str | None:
    """Ищет первый существующий файл конфигурации.

    Returns:
        Путь к файлу или None, если ни один из кандидатов не найден.
    """
    for path in _config_paths():
        if path and os.path.isfile(path):
            return path
    return None


def load(config_path: str | None = None) -> dict[str, Any]:
    """Читает конфиг и дополняет значениями по умолчанию.

    Args:
        config_path: Явный путь к файлу конфигурации. Если None —
            файл ищется автоматически (см. _config_paths).

    Returns:
        Словарь конфига со всеми ключами из DEFAULTS. Относительные
        пути (download_dir, db_path, cookies_file, yt_dlp_path)
        разрешаются относительно каталога файла конфига. Если файл
        не найден, возвращаются только дефолты.
    """
    cfg = dict(DEFAULTS)
    path = config_path or find_config_path()
    if path:
        data = _load_raw(path)
        for key in DEFAULTS:
            if key in data:
                cfg[key] = data[key]
        cfg["_config_path"] = path
        base = os.path.dirname(os.path.abspath(path))
        for key in ("download_dir", "db_path", "cookies_file", "yt_dlp_path"):
            value = cfg.get(key)
            if value and not os.path.isabs(value):
                cfg[key] = os.path.normpath(os.path.join(base, value))
    return cfg
