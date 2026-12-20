import os
from pathlib import Path

prices_dir = Path('enrich/baza/prices')
inn_stats = {}

for inn_dir in prices_dir.iterdir():
    if inn_dir.is_dir():
        total = 0
        for csv_file in inn_dir.glob('*.csv'):
            try:
                with open(csv_file, 'r', encoding='utf-8') as f:
                    total += sum(1 for _ in f) - 1
            except:
                pass
        if total > 0:
            inn_stats[inn_dir.name] = total

print(f'Всего ИНН с данными в prices/: {len(inn_stats)}')
print(f'Топ-20 по количеству строк:')
for inn, count in sorted(inn_stats.items(), key=lambda x: -x[1])[:20]:
    print(f'  {inn}: {count:,} строк')

print(f'\nВсего строк во всех prices/: {sum(inn_stats.values()):,}')
