"""Загрузка конфигурации DLPI из TOML-файла."""

import os

DEFAULTS = {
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

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _config_paths():
    return [
        os.environ.get("DLPI_CONFIG", ""),
        "/etc/dlpi.toml",
        os.path.join(_ROOT, "dlpi.toml"),
    ]


def _parse_simple_toml(text):
    """Минимальный парсер TOML для Python < 3.11: только key = value."""
    data = {}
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


def _load_raw(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        import tomllib

        return tomllib.loads(text)
    except ModuleNotFoundError:
        return _parse_simple_toml(text)


def find_config_path():
    for path in _config_paths():
        if path and os.path.isfile(path):
            return path
    return None


def load(config_path=None):
    """Читает конфиг и дополняет дефолтами.

    Относительные пути разрешаются относительно каталога конфига.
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
