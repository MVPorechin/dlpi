"""Браузерная проверка React-фронтенда DLPI (playwright, headless).

Запускать при работающем gunicorn на 127.0.0.1:8123
(см. tests/ui_check.py в документации).
"""

import sys

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8123/"
errors = []


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(URL, wait_until="networkidle")

        # 1. страница отрендерилась
        page.wait_for_selector(".ant-layout", timeout=10000)
        assert page.locator("text=DLPI").first.is_visible(), "заголовок не виден"
        assert page.locator("text=Скачать").first.is_visible(), "форма не отрендерилась"
        print("OK: рендер (шапка, форма, история)")

        # 2. версия yt-dlp подтянулась из /api/health
        page.wait_for_selector("text=yt-dlp: 2025.01.01 (stub)", timeout=10000)
        print("OK: health-данные")

        # 3. добавление задачи через форму
        page.fill("input[placeholder*='Ссылка']", "https://youtube.com/watch?v=uitest1")
        page.locator("button:has-text('Скачать')").last.click()
        page.wait_for_selector("text=Задача добавлена в очередь", timeout=5000)
        print("OK: добавление задачи (message.success)")

        # 4. задача появилась и качается (stub yt-dlp): заголовок-заглушка,
        #    затем статус «готово» и срок хранения в истории
        page.wait_for_selector("text=Тестовое видео", timeout=15000)
        page.wait_for_selector(".ant-tag:has-text('готово')", timeout=30000)
        page.wait_for_selector("text=/файл удалится через/", timeout=10000)
        print("OK: статус задачи обновился до «готово», срок хранения виден")

        # 5. панель настроек открывается
        page.locator(".ant-collapse-header").click()
        page.wait_for_selector("text=Настройки хранения", timeout=5000)
        page.wait_for_selector("text=Сейчас:", timeout=5000)
        print("OK: панель настроек хранения")

        # 6. история содержит завершённую задачу
        assert page.locator("text=История").first.is_visible()
        print("OK: список история")

        browser.close()

    real_errors = [e for e in errors if "favicon" not in e.lower()]
    if real_errors:
        print("ОШИБКИ КОНСОЛИ:")
        for e in real_errors:
            print(" -", e)
        return 1
    print("ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ, ошибок консоли нет")
    return 0


if __name__ == "__main__":
    sys.exit(main())
