from pathlib import Path

files = [
    'enrich/potok_driver.py',
    'enrich/build_sites_seed.py',
    'enrich/catalog_crawl.py',
    'enrich/price_discovery.py',
]

for f in files:
    p = Path(f)
    if p.exists():
        print(f'\n{"="*60}')
        print(f'ФАЙЛ: {f}')
        print(f'{"="*60}')
        with open(p, 'r', encoding='utf-8') as fh:
            content = fh.read()
        # Первая страница + строки с main/if __name__
        lines = content.split('\n')
        print(f'Всего строк: {len(lines)}')
        print('\n--- Первые 30 строк (импорты, суть) ---')
        for line in lines[:30]:
            print(line)
        print('\n--- Строки с main/argparse ---')
        for i, line in enumerate(lines, 1):
            if 'main(' in line or 'if __name__' in line or 'argparse' in line:
                print(f'{i}: {line}')
