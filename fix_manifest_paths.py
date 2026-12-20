import csv
from pathlib import Path

manifest = Path('enrich/baza/prices_manifest.csv')
rows = list(csv.DictReader(manifest.open(encoding='utf-8-sig'), delimiter=';'))

print('=== Исправление путей в манифесте ===')
fixed = 0

for row in rows:
    files = row.get('Файлы', '').strip()
    if files and files.startswith('prices/'):
        # Убираем префикс prices/
        row['Файлы'] = files[7:]  # 7 символов = len('prices/')
        fixed += 1

print(f'Исправлено строк: {fixed}')

# Записываем обратно
with manifest.open('w', encoding='utf-8-sig', newline='') as f:
    writer = csv.DictWriter(f, fieldnames=rows[0].keys(), delimiter=';')
    writer.writeheader()
    writer.writerows(rows)

print('✅ Манифест обновлён')

# Проверяем первый пример
print('\n=== Проверка ===')
test_row = rows[0]
files = test_row.get('Файлы', '')
inn = test_row.get('ИНН', '')
full_path = Path('enrich/baza/prices') / inn / files.split(',')[0].strip()
print(f'Путь: {full_path}')
print(f'Существует: {full_path.exists()}')
