#!/usr/bin/env python3
"""Атомарная запись json-стейтов: пишем во временный файл и переименовываем.
Убийство процесса ровно посреди json.dump больше не оставляет битый стейт —
checkpoint либо старый целый, либо новый целый."""
import json, os, tempfile
from pathlib import Path


def atomic_json_dump(obj, path, **kw):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_",
                               suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            kw.setdefault("ensure_ascii", False)
            json.dump(obj, fh, **kw)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
