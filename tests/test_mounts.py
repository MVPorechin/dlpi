"""Юнит-тесты поиска дисков из fstab/proc/mounts (без реальной системы)."""

import os

from dlpi_app.mounts import (
    _unescape,
    find_disk_candidates,
    read_fstab,
    read_mounts,
    suggest_download_dir,
)


def _prefix(tmp_path):
    """Префикс точки монтирования, имитирующий /mnt/ внутри tmp_path."""
    return str(tmp_path / "mnt") + os.sep


def test_unescape():
    assert _unescape("/mnt/my\\040disk") == "/mnt/my disk"
    assert _unescape("/normal/path") == "/normal/path"
    assert _unescape("") == ""


def test_read_fstab_skips_comments(tmp_path):
    fstab = tmp_path / "fstab"
    fstab.write_text(
        "# комментарий\n"
        "\n"
        "UUID=abc /mnt/data ext4 defaults 0 2\n"
        "/dev/sdb1 /mnt/usb ext4 defaults 0 2\n",
        encoding="utf-8",
    )
    entries = read_fstab(str(fstab))
    assert [e["mountpoint"] for e in entries] == ["/mnt/data", "/mnt/usb"]
    assert entries[0]["device"] == "UUID=abc"


def test_read_mounts_parses_and_unescapes(tmp_path):
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "sysfs /sys sysfs ro,nosuid 0 0\n/dev/sdb1 /mnt/my\\040disk ext4 rw 0 0\n",
        encoding="utf-8",
    )
    mounted = read_mounts(str(mounts))
    assert "/sys" in mounted
    assert "/mnt/my disk" in mounted
    assert mounted["/mnt/my disk"]["fstype"] == "ext4"


def test_missing_files_return_empty(tmp_path):
    prefix = _prefix(tmp_path)
    assert find_disk_candidates(str(tmp_path / "m"), str(tmp_path / "f"), prefix) == []
    assert suggest_download_dir(str(tmp_path / "m"), str(tmp_path / "f"), prefix) is None


def test_candidates_from_fstab_with_mount_state(tmp_path):
    disk = tmp_path / "mnt" / "usb"
    disk.mkdir(parents=True)
    unmounted = tmp_path / "mnt" / "unmounted"

    fstab = tmp_path / "fstab"
    fstab.write_text(
        f"UUID=a {disk} ext4 defaults 0 2\nUUID=b {unmounted} ext4 defaults 0 2\n",
        encoding="utf-8",
    )
    mounts = tmp_path / "mounts"
    mounts.write_text(f"/dev/sdb1 {disk} ext4 rw 0 0\n", encoding="utf-8")

    cands = find_disk_candidates(str(mounts), str(fstab), _prefix(tmp_path))
    assert len(cands) == 2
    # записный смонтированный — первый
    assert cands[0]["path"] == str(disk)
    assert cands[0]["mounted"] is True
    assert cands[0]["writable"] is True
    assert cands[0]["device"] == "/dev/sdb1"
    # несмонтированный — второй, с пометкой
    assert cands[1]["path"] == str(unmounted)
    assert cands[1]["mounted"] is False
    assert cands[1]["writable"] is False


def test_mounted_only_in_proc_not_in_fstab(tmp_path):
    disk = tmp_path / "mnt" / "extra"
    disk.mkdir(parents=True)

    fstab = tmp_path / "fstab"
    fstab.write_text("", encoding="utf-8")
    mounts = tmp_path / "mounts"
    mounts.write_text(f"/dev/sdc1 {disk} ext4 rw 0 0\n", encoding="utf-8")

    cands = find_disk_candidates(str(mounts), str(fstab), _prefix(tmp_path))
    assert len(cands) == 1
    assert cands[0]["path"] == str(disk)
    assert cands[0]["mounted"] is True


def test_suggest_download_dir_picks_writable(tmp_path):
    disk = tmp_path / "mnt" / "usb"
    disk.mkdir(parents=True)

    fstab = tmp_path / "fstab"
    fstab.write_text(f"UUID=x {disk} ext4 defaults 0 2\n", encoding="utf-8")
    mounts = tmp_path / "mounts"
    mounts.write_text(f"/dev/sdb1 {disk} ext4 rw 0 0\n", encoding="utf-8")

    suggested = suggest_download_dir(str(mounts), str(fstab), _prefix(tmp_path))
    assert suggested == os.path.join(str(disk), "downloads")
