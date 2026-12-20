"""HTTP-клиент для poiskmetalla.ru.

- Грузит cookies из JSON, экспортированного расширением Cookie-Editor.
- Делает GET с задержкой 1–2 сек между запросами (вежливость к серверу).
- Возвращает HTML страницы как строку. Парсинг и геологика — выше.
"""
from __future__ import annotations

import json
import logging
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests


log = logging.getLogger(__name__)


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}


class AuthError(RuntimeError):
    """Сессия просрочена или cookies невалидны — нужен новый экспорт."""


class FetchError(RuntimeError):
    """Общая ошибка скачивания (HTTP-ошибка, таймаут и т.п.)."""


class MaintenanceError(RuntimeError):
    """Сайт на ночном обновлении («откроется утром») — данных нет, прогон пропускаем."""


def _parse_cookie_header(raw: str) -> list[dict[str, Any]]:
    """Разобрать строку заголовка `Cookie:` в список {name, value}.

    Принимает то, что копируется из DevTools → Network → Request Headers →
    строка Cookie (например: "__cldm_sess=abc; __cldm_vis=def").
    Ведущий "Cookie:" — если случайно скопирован — отрезается.
    """
    raw = raw.strip()
    if raw.lower().startswith("cookie:"):
        raw = raw.split(":", 1)[1].strip()
    out: list[dict[str, Any]] = []
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if name:
            out.append({"name": name, "value": value.strip(), "domain": "poiskmetalla.ru", "path": "/"})
    return out


def load_cookies_from_cookie_editor(path: str | Path) -> list[dict[str, Any]]:
    """Прочитать cookies из файла в одном из поддерживаемых форматов.

    Понимает три формата (определяется по содержимому):
      1. JSON-массив от расширения Cookie-Editor: [{"name":..,"value":..}, ...];
      2. JSON-объект пар имя→значение: {"__cldm_sess": "abc", ...};
      3. Сырая строка заголовка `Cookie:` из DevTools (name=value; name2=value2).

    Возвращает список «сырых» dict — применение к сессии в apply_cookies().
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"{path}: файл cookies пуст")

    if text[0] == "[":
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError(f"{path}: ожидался JSON-массив cookies")
        return data

    if text[0] == "{":
        obj = json.loads(text)
        if not isinstance(obj, dict):
            raise ValueError(f"{path}: ожидался JSON-объект имя→значение")
        return [
            {"name": k, "value": v, "domain": "poiskmetalla.ru", "path": "/"}
            for k, v in obj.items()
        ]

    # Иначе — сырая строка заголовка Cookie из DevTools.
    cookies = _parse_cookie_header(text)
    if not cookies:
        raise ValueError(
            f"{path}: не удалось разобрать cookies — ни JSON, ни строка вида name=value; name2=value2"
        )
    return cookies


def apply_cookies(session: requests.Session, cookies: list[dict[str, Any]]) -> int:
    """Применить cookies (формат Cookie-Editor) к requests.Session.

    Возвращает количество применённых cookies.
    """
    applied = 0
    for c in cookies:
        name = c.get("name")
        value = c.get("value")
        if not name or value is None:
            continue
        session.cookies.set(
            name,
            value,
            domain=c.get("domain") or "poiskmetalla.ru",
            path=c.get("path") or "/",
        )
        applied += 1
    return applied


def make_session(
    cookies_path: str | Path,
    user_agent: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> requests.Session:
    """Собрать готовую сессию: cookies + браузерные заголовки."""
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    if user_agent:
        session.headers["User-Agent"] = user_agent
    if extra_headers:
        session.headers.update(extra_headers)

    cookies = load_cookies_from_cookie_editor(cookies_path)
    n = apply_cookies(session, cookies)
    if n == 0:
        raise ValueError(f"{cookies_path}: не загружено ни одного cookie")
    log.info("loaded %d cookies from %s", n, cookies_path)
    return session


def _looks_like_login_page(html: str, url: str) -> bool:
    """Эвристика: страница похожа на форму логина (сессия просрочена)."""
    if "/login" in url or "/auth" in url:
        return True
    lowered = html[:8000].lower()
    # Маркеры формы логина и при этом отсутствие нашей таблицы.
    has_login_form = (
        ('name="password"' in lowered or "type=\"password\"" in lowered)
        and "table_metall" not in lowered
    )
    return has_login_form


def _looks_like_maintenance(html: str) -> bool:
    """Эвристика: страница ночного обновления сайта («откроется утром»)."""
    low = html[:5000].lower()
    return ("откроется утром" in low) or ("поиск металла обновляется" in low)


@dataclass
class Fetcher:
    """Обёртка над requests.Session с задержкой, ретраем и проверкой авторизации.

    delay_range   — границы случайной паузы перед каждым запросом, секунды.
    timeout       — таймаут одного запроса, секунды.
    max_retries   — сколько раз повторить при сетевой ошибке или HTTP 5xx/429.
    retry_backoff — базовая пауза перед ретраем (умножается на номер попытки).
    """

    session: requests.Session
    delay_range: tuple[float, float] = (1.0, 2.0)
    timeout: float = 30.0
    max_retries: int = 2
    retry_backoff: float = 3.0

    def fetch(self, url: str) -> str:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            delay = random.uniform(*self.delay_range)
            log.debug("sleep %.2fs before GET %s (attempt %d)", delay, url, attempt + 1)
            time.sleep(delay)

            try:
                r = self.session.get(url, timeout=self.timeout, allow_redirects=True)
            except requests.RequestException as e:
                last_exc = e
                if attempt < self.max_retries:
                    backoff = self.retry_backoff * (attempt + 1)
                    log.warning("GET %s failed (%s), retry in %.1fs", url, e.__class__.__name__, backoff)
                    time.sleep(backoff)
                    continue
                raise FetchError(f"GET {url} failed after {attempt + 1} attempts: {e}") from e

            # Логируем сигналы rate-limit, если сервер их прислал
            for h in ("Retry-After", "X-RateLimit-Remaining", "X-RateLimit-Reset"):
                if h in r.headers:
                    log.warning("rate-limit header %s=%s on %s", h, r.headers[h], url)

            if r.status_code == 429 or r.status_code >= 500:
                last_exc = FetchError(f"HTTP {r.status_code}")
                if attempt < self.max_retries:
                    retry_after = float(r.headers.get("Retry-After", self.retry_backoff * (attempt + 1)))
                    log.warning("GET %s → HTTP %d, retry in %.1fs", url, r.status_code, retry_after)
                    time.sleep(retry_after)
                    continue
                raise FetchError(f"GET {url} → HTTP {r.status_code} (final)")

            if r.status_code >= 400:
                raise FetchError(f"GET {url} → HTTP {r.status_code}")

            html = r.text
            if _looks_like_maintenance(html):
                raise MaintenanceError(
                    f"GET {url}: сайт на ночном обновлении (откроется утром). "
                    f"Запусти сбор днём."
                )
            if _looks_like_login_page(html, r.url):
                raise AuthError(
                    f"GET {url} вернул похожее на логин содержимое "
                    f"(итоговый URL: {r.url}). Похоже, cookies просрочены."
                )
            return html

        # Не должно случиться, но на всякий случай
        raise FetchError(f"GET {url} exhausted retries") from last_exc
