# SearXNG — локальный поиск для добора сайтов

`dobor_saitov.py` ходит в SearXNG на `localhost:8888` (движки yandex, duckduckgo,
google; format=json). Если SearXNG не поднят — добор тихо пропускается.

## Подъём (Docker Desktop)

Конфиг лежит в репо: `searxng/settings.yml` (включён format=json, лимитер выключен —
инстанс локальный).

```bat
docker run -d --name searxng --restart unless-stopped -p 8888:8080 ^
  -v "%CD%\searxng:/etc/searxng:rw" searxng/searxng:latest
```

Проверка: `http://localhost:8888/search?q=test&format=json` → JSON с results.

Стоп/старт: `docker stop searxng` / `docker start searxng`.

## Заметки по этому ПК (2026-11-14)

- Docker Desktop был настроен без WSL-движка (`"WslEngineEnabled": false` в
  `%APPDATA%\Docker\settings-store.json`) — включён вручную.
- Backend падал с `unable to get 'ProgramData'`, если Docker запущен из сессии без
  переменной окружения `ProgramData`. При запуске из терминала: сначала
  `set ProgramData=C:\ProgramData` (или запускать с рабочего стола).
- Старый `docker_data.vhdx` (май 2026, шиномонтаж) мешал старту — вынесен в
  `%LOCALAPPDATA%\Docker\wsl.bak`. Docker создал дистрибутив заново, старые образы
  не пережили (образ searxng скачивается `docker pull` за ~1.5 мин).
- Если `docker` ругается на `docker-credential-desktop` — добавить в PATH
  `C:\Program Files\Docker\Docker\resources\bin`.

## Антибан

SearXNG скрапит Яндекс/Google — темп добора 3–7 с между запросами (`DELAY` в
`dobor_saitov.py`), не ускорять. Яндекс периодически кидает капчу — тогда его
результаты пустые, добор идёт по duckduckgo/google.
