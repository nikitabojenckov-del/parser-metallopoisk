from pathlib import Path

# 1. Проверяем флаг отключения LLM
print('=== Проверка флага ===')
flag = Path('enrich/baza/llm_disabled.flag')
if flag.exists():
    print(f'⚠️ ФЛАГ СУЩЕСТВУЕТ: {flag}')
    print(f'Содержимое: {flag.read_text(encoding="utf-8")[:500]}')
    print(f'Время создания: {flag.stat().st_mtime}')
else:
    print('✅ Флага нет, LLM должен работать')

# 2. Ищем вызов API в llm_price_extract.py
print('\n=== llm_price_extract.py: вызов LLM ===')
content = Path('enrich/llm_price_extract.py').read_text(encoding='utf-8')
lines = content.split('\n')

# Импорты
print('--- Импорты ---')
for i, line in enumerate(lines[:40], 1):
    if 'import' in line and not line.strip().startswith('#'):
        print(f'{i}: {line}')

print('\n--- Вызовы API ---')
for i, line in enumerate(lines, 1):
    if any(kw in line for kw in ['completion', 'chat.completions', 'openai', 'yandex', 'httpx', 'requests.post', 'modelUri', 'foundationModels', 'api_key']):
        if not line.strip().startswith('#'):
            print(f'{i}: {line}')

print('\n--- Обработка ответа ---')
for i, line in enumerate(lines, 1):
    if any(kw in line for kw in ['usage', 'tokens', 'input_text', 'completionTokens', 'prompt_tokens', 'parse', 'json.loads']):
        if not line.strip().startswith('#'):
            print(f'{i}: {line}')

print('\n--- PRICE_OK (проверка цены) ---')
for i, line in enumerate(lines, 1):
    if 'PRICE_OK' in line or 'def price' in line.lower():
        print(f'{i}: {line}')
