from pathlib import Path

# Читаем llm_batch.py полностью
content = Path('enrich/llm_batch.py').read_text(encoding='utf-8')
lines = content.split('\n')

print('=== llm_batch.py: основные блоки ===\n')

# 1. Импорты и константы
print('--- Импорты и конфиг ---')
for i, line in enumerate(lines[:80], 1):
    if line.strip() and not line.startswith('#'):
        print(f'{i}: {line}')

print('\n--- Работа с LLM и фрагментами ---')
for i, line in enumerate(lines, 1):
    if any(kw in line for kw in ['def ', 'fragment', 'LLM', 'completion', 'messages', 'prompt', 'extract', 'price']):
        if not line.strip().startswith('#') and i > 80:
            print(f'{i}: {line}')

print('\n--- Обработка xlsx/xls ---')
for i, line in enumerate(lines, 1):
    if any(kw in line for kw in ['xlsx', 'xls', 'openpyxl', 'xlrd', 'pandas', 'DataFrame', 'read_excel']):
        if not line.strip().startswith('#'):
            print(f'{i}: {line}')
