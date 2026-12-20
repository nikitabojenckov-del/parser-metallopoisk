import csv
from pathlib import Path
from collections import Counter

# 1. Манифест - что собрано
manifest = Path('enrich/baza/prices_manifest.csv')
manifest_inns = set()
types = Counter()
if manifest.exists():
    with open(manifest, 'r', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f, delimiter=';')
        for row in reader:
            inn = row.get('ИНН', '').strip()
            if inn:
                manifest_inns.add(inn)
                t = row.get('Тип', '').strip()
                types[t] += 1

print(f'=== Манифест: {len(manifest_inns)} ИНН ===')
print(f'Типы источников:')
for t, c in types.most_common():
    print(f'  {t}: {c}')

# 2. Папка prices - что реально скачано
prices_dir = Path('enrich/baza/prices')
prices_inns = {d.name for d in prices_dir.iterdir() if d.is_dir() and (d.name != 'tmp')}

print(f'\n=== Папка prices: {len(prices_inns)} ИНН ===')

# 3. Экспорт - что попало в CRM
export = Path('enrich/baza/prices_export.csv')
export_inns = set()
if export.exists():
    with open(export, 'r', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f, delimiter=';')
        for row in reader:
            inn = row.get('ИНН', '').strip()
            if inn:
                export_inns.add(inn)

print(f'\n=== Экспорт: {len(export_inns)} ИНН ===')

# 4. Где теряются данные
in_prices_not_export = prices_inns - export_inns
in_manifest_not_prices = manifest_inns - prices_inns

print(f'\n=== Анализ потерь ===')
print(f'В prices/ но не в экспорте: {len(in_prices_not_export)} ИНН')
print(f'В манифесте но не в prices/: {len(in_manifest_not_prices)} ИНН')

print(f'\n=== Примеры ИНН в prices/ но не в экспорте (первые 10) ===')
for inn in sorted(in_prices_not_export)[:10]:
    inn_dir = prices_dir / inn
    files = list(inn_dir.glob('*.csv')) + list(inn_dir.glob('*.html')) + list(inn_dir.glob('*.xlsx'))
    print(f'  {inn}: {len(files)} файлов')
