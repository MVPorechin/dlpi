"""Поиск дисков для загрузок по /etc/fstab и /proc/mounts.

DietPi монтирует USB-диски в /mnt/... — такие разделы считаются
кандидатами на каталог загрузок. Приоритет у реально смонтированных
и доступных на запись. Пути к файлам системы параметризуются,
чтобы модуль можно было тестировать на любой ОС.
"""

from __future__ import annotations

import os
from typing import Any

# Точка монтирования, с которой начинаются USB-диски на DietPi.
MOUNT_PREFIX = "/mnt/"

# Тип записи о диске-кандидате.
DiskCandidate = dict[str, Any]


def _unescape(value: str) -> str:
    """Раскрывает escape-последовательности файловой системы.

    /proc/mounts кодирует пробелы как ``\\040`` и другие спецсимволы
    трёхзначными восьмеричными кодами.

    Args:
        value: Строка с экранированными символами.

    Returns:
        Строка с раскрытыми символами.
    """
    out = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if (
            ch == "\\"
            and i + 3 < n
            and value[i + 1].isdigit()
            and value[i + 2].isdigit()
            and value[i + 3].isdigit()
        ):
            out.append(chr(int(value[i + 1 : i + 4], 8)))
            i += 4
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def read_fstab(path: str = "/etc/fstab") -> list[dict[str, str]]:
    """Читает записи /etc/fstab.

    Args:
        path: Путь к файлу fstab.

    Returns:
        Список словарей ``{device, mountpoint, fstype}`` в порядке
        строк файла. Пустой список, если файл нечитаем.
    """
    entries: list[dict[str, str]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) < 3:
                    continue
                entries.append({"device": parts[0], "mountpoint": parts[1], "fstype": parts[2]})
    except OSError:
        pass
    return entries


def read_mounts(path: str = "/proc/mounts") -> dict[str, dict[str, str]]:
    """Читает список сейчас смонтированных файловых систем.

    Args:
        path: Путь к файлу mounts (на Linux — /proc/mounts).

    Returns:
        Словарь «точка монтирования → {device, fstype}». Пустой
        словарь, если файл нечитаем.
    """
    mounted: dict[str, dict[str, str]] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                fields = line.split()
                if len(fields) < 3:
                    continue
                mounted[_unescape(fields[1])] = {
                    "device": fields[0],
                    "fstype": fields[2],
                }
    except OSError:
        pass
    return mounted


def find_disk_candidates(
    mounts_path: str = "/proc/mounts",
    fstab_path: str = "/etc/fstab",
    prefix: str = MOUNT_PREFIX,
) -> list[DiskCandidate]:
    """Ищет диски-кандидаты на каталог загрузок.

    Кандидат — раздел из fstab (или из реально смонтированных ФС),
    точка монтирования которого начинается с ``prefix`` (по умолчанию
    /mnt/). Записи fstab идут первыми в порядке файла; дополнительно
    добавляются смонтированные разделы под prefix, отсутствующие в fstab.

    Args:
        mounts_path: Файл со списком смонтированных ФС (тесты подменяют).
        fstab_path: Файл fstab (тесты подменяют).
        prefix: Префикс точки монтирования для отбора дисков.

    Returns:
        Список ``{path, device, fstype, mounted, writable}``,
        отсортированный: сначала смонтированные и доступные на запись.
    """
    mounted = read_mounts(mounts_path)
    candidates: list[DiskCandidate] = []
    seen: set[str] = set()

    # сначала fstab: порядок записей = порядок подключения дисков
    for entry in read_fstab(fstab_path):
        mp = entry["mountpoint"]
        if not mp.startswith(prefix) or mp in seen:
            continue
        seen.add(mp)
        is_mounted = mp in mounted
        info = mounted.get(mp, {})
        candidates.append(
            {
                "path": mp,
                "device": info.get("device", entry["device"]),
                "fstype": info.get("fstype", entry["fstype"]),
                "mounted": is_mounted,
                "writable": is_mounted and os.access(mp, os.W_OK | os.X_OK),
            }
        )

    # если в fstab нет нужных записей — всё, что смонтировано в <prefix>
    for mp, info in sorted(mounted.items()):
        if not mp.startswith(prefix) or mp in seen:
            continue
        seen.add(mp)
        candidates.append(
            {
                "path": mp,
                "device": info["device"],
                "fstype": info["fstype"],
                "mounted": True,
                "writable": os.access(mp, os.W_OK | os.X_OK),
            }
        )

    candidates.sort(key=lambda c: (not c["writable"], not c["mounted"]))
    return candidates


def suggest_download_dir(
    mounts_path: str = "/proc/mounts",
    fstab_path: str = "/etc/fstab",
    prefix: str = MOUNT_PREFIX,
) -> str | None:
    """Предлагает каталог загрузок по умолчанию.

    Берёт первый диск-кандидат, доступный на запись, и возвращает
    ``<диск>/downloads``.

    Args:
        mounts_path: Файл со списком смонтированных ФС.
        fstab_path: Файл fstab.
        prefix: Префикс точки монтирования для отбора дисков.

    Returns:
        Путь вида ``/mnt/<диск>/downloads`` или None, если записи
        дисков нет или диск недоступен на запись.
    """
    for cand in find_disk_candidates(mounts_path, fstab_path, prefix):
        if cand["writable"]:
            return os.path.join(cand["path"], "downloads")
    return None
