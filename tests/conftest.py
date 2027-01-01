"""Фикстуры pytest: приложение с временной БД и заглушкой yt-dlp."""

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

STUB = os.path.join(ROOT, "tests", "stub-ytdlp.py")


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    """Одно приложение на сессию: интеграционные тесты с реальным
    фоновым воркером, свежая временная база и каталог загрузок."""
    base = tmp_path_factory.mktemp("dlpi")
    cfg_path = base / "dlpi-test.toml"
    cfg_path.write_text(
        "\n".join(
            [
                'listen = "127.0.0.1"',
                "port = 0",
                f'download_dir = "{base / "downloads"}"',
                f'db_path = "{base / "jobs.db"}"',
                f'yt_dlp_path = "{STUB}"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    os.environ["DLPI_CONFIG"] = str(cfg_path)

    from dlpi_app import create_app

    application = create_app()
    application.config["TESTING"] = True
    yield application
    os.environ.pop("DLPI_CONFIG", None)


@pytest.fixture()
def client(app):
    return app.test_client()
