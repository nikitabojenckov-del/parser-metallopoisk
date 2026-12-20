# -*- coding: utf-8 -*-
"""Обёртка для resklad-msk.bat: город захардкожен, чтобы в bat не было кириллицы
(cmd ломает UTF-8 в CP866). Dry-run: только отчёт, --write добавит агент."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import resklad

if __name__ == "__main__":
    sys.argv = ["resklad.py", "москва"]
    resklad.main()
