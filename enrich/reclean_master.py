import pandas as pd

# Определяем стоп-ОКВЭД
STOP_OKVED = {'46.71', '46.73', '38.32', '25.6'}

# Читаем мастер-базу
input_file = 'c:\\Users\\Я\\Yandex.Disk\\ProjectsCloud\\parser-metallopoisk\\enrich\\baza\\postavshiki_master.csv'
output_file = 'c:\\Users\\Я\\Yandex.Disk\\ProjectsCloud\\parser-metallopoisk\\enrich\\baza\\postavshiki_master_cleaned.csv'

# Читаем CSV файл с учетом кодировки и разделителя
df = pd.read_csv(input_file, sep=';', encoding='utf-8')

# Количество измененных строк
changed_count = 0

# Применяем логику обработки
for index, row in df.iterrows():
    # Проверяем, является ли ОКВЭД стоп-ОКВЭД
    if row['Осн.ОКВЭД'] in STOP_OKVED:
        # Проверяем исключения
        if (
            row['Е-Металл'] == 'да' or
            any(keyword in row['Название'].lower() for keyword in ['металлопрокат', 'металлобаза', 'металлоторг', 'прокат', 'металлсервис']) or
            (pd.notna(row['Сайт: сортамент']) and int(row['Сайт: сортамент']) >= 3 and row['Сайт: склад'] == 'да') or
            any(row['Почему'].startswith(prefix) for prefix in ['ручная метка', 'глобальная метка', 'ревизия'])
        ):
            continue  # Пропускаем строку, если она соответствует исключению
        else:
            # Меняем вердикт на "не то" или "обработка"
            df.at[index, 'Вердикт'] = 'не то'
            changed_count += 1

# Сохраняем результат в новый файл
df.to_csv(output_file, sep=';', index=False, encoding='utf-8')

# Выводим количество измененных строк
print(f'Количество измененных строк: {changed_count}')