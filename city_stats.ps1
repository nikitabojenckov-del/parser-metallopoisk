<#
.SYNOPSIS
Сводка «город x вердикт x позиции» по мастер-базе и выгрузке прайсов (без Excel).

.DESCRIPTION
Читает (ТОЛЬКО чтение, ничего не пишет) два csv с разделителем ';' в UTF-8:
  enrich\baza\postavshiki_master.csv — Вердикт; Название; ...; Город; ...; ИНН; ...
  enrich\baza\prices_export.csv      — ИНН; Поставщик; ГородСклада; ... (244 тыс. строк)
Поля в кавычках и ';' внутри кавычек разбираются корректно (quote-aware парсер).

Считает:
  1) по каждому городу мастер-базы — сколько поставщиков / перекупов / кандидатов / прочих;
  2) по каждому ИНН из prices_export — сколько позиций (строк);
  3) связка «город <-> позиции» двумя способами:
     • «Позиций (ИНН мастера)»  — сумма позиций тех ИНН, которые в мастер-базе
       числятся за этим городом (строгое сопоставление по ИНН; у сетей в мастере
       один город — их позиции по другим складам сюда не попадают);
     • «Позиций (ГородСклада)» — позиции, у которых в prices_export совпал
       «ГородСклада» (реальное распределение позиций сети по городам складов).

Скорость: разбор CSV — на встроенном C# (Add-Type + StreamReader), без
Import-Csv и без Excel; ~244 тыс. строк обходятся за считанные секунды.

.PARAMETER Master
Путь к мастер-базе (по умолчанию enrich\baza\postavshiki_master.csv).

.PARAMETER Prices
Путь к выгрузке прайсов (по умолчанию enrich\baza\prices_export.csv).

.PARAMETER Sort
Сортировка таблицы городов: Позиций (по «Позиций (ГородСклада)», по умолчанию),
Поставщиков или Город.

.PARAMETER TopCities
Сколько городов показать в таблице (0 = все).

.PARAMETER TopInn
Сколько ИНН показать во второй таблице (0 = все).

.EXAMPLE
  .\city_stats.ps1
  .\city_stats.ps1 -Sort Поставщиков
  .\city_stats.ps1 -TopCities 30 -TopInn 10
#>
[CmdletBinding()]
param(
    [string]$Master = '',
    [string]$Prices = '',
    [ValidateSet('Позиций', 'Поставщиков', 'Город')]
    [string]$Sort = 'Позиций',
    [int]$TopCities = 0,
    [int]$TopInn = 0
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# Пути по умолчанию — относительно самого скрипта (фолбэк, если $PSScriptRoot пуст)
$scriptDir = $PSScriptRoot
if (-not $scriptDir) { $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $Master) { $Master = Join-Path $scriptDir 'enrich\baza\postavshiki_master.csv' }
if (-not $Prices) { $Prices = Join-Path $scriptDir 'enrich\baza\prices_export.csv' }

foreach ($p in @($Master, $Prices)) {
    if (-not (Test-Path -LiteralPath $p)) { throw "Файл не найден: $p" }
}

# ---- Быстрый CSV-разбор на C#: поля в кавычках, ';' внутри кавычек, "" = кавычка ----
if (-not ('CityStatsCsv' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

public static class CityStatsCsv
{
    private static string[] SplitLine(string line, char sep)
    {
        var res = new List<string>(24);
        var sb = new StringBuilder(256);
        bool inQ = false;
        for (int i = 0; i < line.Length; i++)
        {
            char c = line[i];
            if (inQ)
            {
                if (c == '"')
                {
                    if (i + 1 < line.Length && line[i + 1] == '"') { sb.Append('"'); i++; }
                    else { inQ = false; }
                }
                else { sb.Append(c); }
            }
            else
            {
                if (c == '"') { inQ = true; }
                else if (c == sep) { res.Add(sb.ToString()); sb.Length = 0; }
                else { sb.Append(c); }
            }
        }
        res.Add(sb.ToString());
        return res.ToArray();
    }

    // Открываем на чтение даже если файл прямо сейчас пишет другой процесс
    // (LLM-джоб/синхронизация): FileShare.ReadWrite|Delete вместо монопольного чтения.
    private static StreamReader OpenRead(string path)
    {
        var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        return new StreamReader(fs, Encoding.UTF8, true);
    }

    private static int FindColumn(string[] header, string name)
    {
        for (int j = 0; j < header.Length; j++)
            if (header[j].Trim() == name) return j;
        throw new Exception("Column not found: " + name);
    }

    // Снять одно поле (остальные не разбираем) — быстро, без аллокаций на чужие колонки.
    private static string GetField(string line, char sep, int target)
    {
        int cur = 0;
        bool inQ = false;
        int start = 0;
        for (int i = 0; i < line.Length; i++)
        {
            char c = line[i];
            if (inQ)
            {
                if (c == '"')
                {
                    if (i + 1 < line.Length && line[i + 1] == '"') { i++; }
                    else { inQ = false; }
                }
            }
            else if (c == '"') { inQ = true; }
            else if (c == sep)
            {
                if (cur == target) return CleanField(line.Substring(start, i - start));
                cur++;
                start = i + 1;
            }
        }
        if (cur == target) return CleanField(line.Substring(start));
        return "";
    }

    private static string CleanField(string s)
    {
        s = s.Trim();
        if (s.Length >= 2 && s[0] == '"' && s[s.Length - 1] == '"')
            s = s.Substring(1, s.Length - 2).Replace("\"\"", "\"");
        return s.Trim();
    }

    // Выборка нескольких колонок: строки вида [col1, col2, ...] (Trim).
    public static List<string[]> ReadColumns(string path, string[] columnNames, char sep, out long total)
    {
        total = 0;
        var rows = new List<string[]>();
        using (var sr = OpenRead(path))
        {
            string headerLine = sr.ReadLine();
            if (headerLine == null) return rows;
            string[] header = SplitLine(headerLine, sep);
            int[] idx = new int[columnNames.Length];
            for (int k = 0; k < columnNames.Length; k++) idx[k] = FindColumn(header, columnNames[k]);
            string line;
            while ((line = sr.ReadLine()) != null)
            {
                if (line.Length == 0) continue;
                string[] f = SplitLine(line, sep);
                total++;
                string[] row = new string[idx.Length];
                for (int k = 0; k < idx.Length; k++)
                    row[k] = (idx[k] < f.Length ? f[idx[k]] : "").Trim();
                rows.Add(row);
            }
        }
        return rows;
    }

    // Число строк по каждой ключевой колонке (пустые ключи считаются отдельно).
    public static Dictionary<string, long> CountByColumn(string path, string columnName, char sep,
                                                         out long total, out long emptyKeys)
    {
        total = 0;
        emptyKeys = 0;
        var counts = new Dictionary<string, long>(StringComparer.OrdinalIgnoreCase);
        using (var sr = OpenRead(path))
        {
            string headerLine = sr.ReadLine();
            if (headerLine == null) return counts;
            int idx = FindColumn(SplitLine(headerLine, sep), columnName);
            string line;
            while ((line = sr.ReadLine()) != null)
            {
                if (line.Length == 0) continue;
                total++;
                string key = GetField(line, sep, idx);
                if (key.Length == 0) { emptyKeys++; continue; }
                long n;
                counts.TryGetValue(key, out n);
                counts[key] = n + 1;
            }
        }
        return counts;
    }

    // Сколько РАЗНЫХ значений valColumn встречается у каждого ключа keyColumn.
    public static Dictionary<string, int> DistinctCountByColumn(string path, string keyColumn,
                                                                string valColumn, char sep)
    {
        var res = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
        var sets = new Dictionary<string, HashSet<string>>(StringComparer.OrdinalIgnoreCase);
        using (var sr = OpenRead(path))
        {
            string headerLine = sr.ReadLine();
            if (headerLine == null) return res;
            string[] header = SplitLine(headerLine, sep);
            int ik = FindColumn(header, keyColumn);
            int iv = FindColumn(header, valColumn);
            string line;
            while ((line = sr.ReadLine()) != null)
            {
                if (line.Length == 0) continue;
                string key = GetField(line, sep, ik);
                string val = GetField(line, sep, iv);
                if (key.Length == 0 || val.Length == 0) continue;
                HashSet<string> s;
                if (!sets.TryGetValue(key, out s))
                {
                    s = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                    sets[key] = s;
                }
                s.Add(val);
            }
        }
        foreach (var kv in sets) res[kv.Key] = kv.Value.Count;
        return res;
    }
}
'@
}

$sw = [System.Diagnostics.Stopwatch]::StartNew()
function Fmt([object]$v) { return ('{0:N0}' -f [long]$v) }

# ---------- 1. Мастер-база: города x вердикты + карта ИНН -> город ----------
$totalMaster = [long]0
$mRows = [CityStatsCsv]::ReadColumns($Master, [string[]]@('Вердикт', 'Название', 'Город', 'ИНН'), [char]';', [ref]$totalMaster)

$cityStats = @{}   # город -> @{ Post; Pere; Cand; Other }
$innCity = @{}     # ИНН -> город из мастер-базы
$innVerdict = @{}  # ИНН -> вердикт
$innName = @{}     # ИНН -> название
$noCity = 0

foreach ($r in $mRows) {
    $verdict = $r[0]; $name = $r[1]; $city = $r[2]; $inn = $r[3]
    if ($city) {
        $c = $cityStats[$city]
        if ($null -eq $c) { $c = @{ Post = 0; Pere = 0; Cand = 0; Other = 0 }; $cityStats[$city] = $c }
        if ($verdict -eq 'поставщик') { $c.Post++ }
        elseif ($verdict -like 'перекуп*') { $c.Pere++ }
        elseif ($verdict -eq 'кандидат') { $c.Cand++ }
        else { $c.Other++ }
    } else { $noCity++ }
    if ($inn -and -not $innCity.ContainsKey($inn)) {
        $innCity[$inn] = $city
        $innVerdict[$inn] = $verdict
        $innName[$inn] = $name
    }
}

# ---------- 2. prices_export: позиции по ИНН и по ГородСклада ----------
$totalPrices = [long]0; $emptyInn = [long]0
$innCount = [CityStatsCsv]::CountByColumn($Prices, 'ИНН', [char]';', [ref]$totalPrices, [ref]$emptyInn)

$totSklad = [long]0; $emptySklad = [long]0
$skladCount = [CityStatsCsv]::CountByColumn($Prices, 'ГородСклада', [char]';', [ref]$totSklad, [ref]$emptySklad)

$innSkladCities = [CityStatsCsv]::DistinctCountByColumn($Prices, 'ИНН', 'ГородСклада', [char]';')

# ---------- 3. Связка: город -> позиции ----------
$cityPosInn = @{}                  # город мастера -> сумма позиций ИНН, числящихся за городом
$posInnMatched = [long]0
$innsOrphans = New-Object System.Collections.Generic.List[string]
foreach ($kv in $innCount.GetEnumerator()) {
    $inn = $kv.Key
    $n = [long]$kv.Value
    if ($innCity.ContainsKey($inn) -and $innCity[$inn]) {
        $city = $innCity[$inn]
        $cityPosInn[$city] = [long]$cityPosInn[$city] + $n
        $posInnMatched += $n
    } else {
        $innsOrphans.Add($inn)
    }
}

# ---------- 4. Таблица городов ----------
$cityNames = @{}
foreach ($k in $cityStats.Keys) { $cityNames[$k] = 1 }
foreach ($k in $cityPosInn.Keys) { $cityNames[$k] = 1 }
foreach ($k in $skladCount.Keys) { $cityNames[$k] = 1 }

$rows = foreach ($city in $cityNames.Keys) {
    $c = $cityStats[$city]
    $post = 0; $pere = 0; $cand = 0; $other = 0
    if ($null -ne $c) { $post = $c.Post; $pere = $c.Pere; $cand = $c.Cand; $other = $c.Other }
    $pi = [long]0
    if ($cityPosInn.ContainsKey($city)) { $pi = [long]$cityPosInn[$city] }
    $ps = [long]0
    if ($skladCount.ContainsKey($city)) { $ps = [long]$skladCount[$city] }
    [pscustomobject]@{
        City     = $city
        Post     = $post
        Pere     = $pere
        Cand     = $cand
        Other    = $other
        All      = ($post + $pere + $cand + $other)
        PosInn   = $pi
        PosSklad = $ps
    }
}

switch ($Sort) {
    'Поставщиков' {
        $rows = $rows | Sort-Object -Property @{ Expression = { $_.Post }; Descending = $true },
            @{ Expression = { $_.All }; Descending = $true }, @{ Expression = { $_.City }; Descending = $false }
    }
    'Город' {
        $rows = $rows | Sort-Object -Property @{ Expression = { $_.City }; Descending = $false }
    }
    default {
        $rows = $rows | Sort-Object -Property @{ Expression = { $_.PosSklad }; Descending = $true },
            @{ Expression = { $_.PosInn }; Descending = $true },
            @{ Expression = { $_.All }; Descending = $true }, @{ Expression = { $_.City }; Descending = $false }
    }
}

$shown = $rows
if ($TopCities -gt 0) { $shown = $rows | Select-Object -First $TopCities }

$tbl = $shown | Format-Table -AutoSize @(
    @{ Label = 'Город'; Expression = { $_.City }; Align = 'Left' }
    @{ Label = 'Поставщиков'; Expression = { Fmt $_.Post }; Align = 'Right' }
    @{ Label = 'Перекупов'; Expression = { Fmt $_.Pere }; Align = 'Right' }
    @{ Label = 'Кандидатов'; Expression = { Fmt $_.Cand }; Align = 'Right' }
    @{ Label = 'Прочих'; Expression = { Fmt $_.Other }; Align = 'Right' }
    @{ Label = 'Всего'; Expression = { Fmt $_.All }; Align = 'Right' }
    @{ Label = 'Позиций (ИНН мастера)'; Expression = { Fmt $_.PosInn }; Align = 'Right' }
    @{ Label = 'Позиций (ГородСклада)'; Expression = { Fmt $_.PosSklad }; Align = 'Right' }
) | Out-String -Width 260

Write-Output ''
Write-Output '=== 1. ГОРОДА: вердикты мастер-базы + позиции (связка по ИНН и по ГородСклада) ==='
Write-Output $tbl

$sumPost = 0; $sumPere = 0; $sumCand = 0; $sumOther = 0; $sumPosInn = [long]0; $sumPosSklad = [long]0
foreach ($r in $rows) {
    $sumPost += $r.Post; $sumPere += $r.Pere; $sumCand += $r.Cand
    $sumOther += $r.Other; $sumPosInn += $r.PosInn; $sumPosSklad += $r.PosSklad
}
if ($TopCities -gt 0) {
    Write-Output ("Показано городов: {0} из {1} (все — при -TopCities 0)" -f (Fmt @($shown).Count), (Fmt @($rows).Count))
}
Write-Output ("ИТОГО по городам ({0}): поставщиков {1}, перекупов {2}, кандидатов {3}, прочих {4} (всего {5}) | позиций по ИНН мастера {6} | позиций по ГородСклада {7}" -f (Fmt @($rows).Count), (Fmt $sumPost), (Fmt $sumPere), (Fmt $sumCand), (Fmt $sumOther), (Fmt ($sumPost + $sumPere + $sumCand + $sumOther)), (Fmt $sumPosInn), (Fmt $sumPosSklad))

# ---------- 5. Таблица ИНН ----------
Write-Output ''
Write-Output '=== 2. ИНН из prices_export: сколько позиций (строк) ==='
$innRows = foreach ($kv in $innCount.GetEnumerator()) {
    $inn = $kv.Key
    $cityDisp = '(нет в мастере)'
    $verdict = ''
    $name = ''
    if ($innCity.ContainsKey($inn)) {
        if ($innCity[$inn]) { $cityDisp = $innCity[$inn] }
        $verdict = $innVerdict[$inn]
        $name = $innName[$inn]
    }
    $sc = 0
    if ($innSkladCities.ContainsKey($inn)) { $sc = $innSkladCities[$inn] }
    [pscustomobject]@{
        Inn         = $inn
        Pos         = [long]$kv.Value
        SkladCities = $sc
        City        = $cityDisp
        Verdict     = $verdict
        Name        = $name
    }
}
$innRows = $innRows | Sort-Object -Property @{ Expression = { $_.Pos }; Descending = $true }
if ($TopInn -gt 0) { $innRows = $innRows | Select-Object -First $TopInn }
$tbl2 = $innRows | Format-Table -AutoSize @(
    @{ Label = 'ИНН'; Expression = { $_.Inn }; Align = 'Left' }
    @{ Label = 'Позиций'; Expression = { Fmt $_.Pos }; Align = 'Right' }
    @{ Label = 'Городов склада'; Expression = { Fmt $_.SkladCities }; Align = 'Right' }
    @{ Label = 'Город (мастер)'; Expression = { $_.City }; Align = 'Left' }
    @{ Label = 'Вердикт'; Expression = { $_.Verdict }; Align = 'Left' }
    @{ Label = 'Название'; Expression = { $_.Name }; Align = 'Left' }
) | Out-String -Width 260
Write-Output $tbl2

# ---------- 6. Диагностика ----------
Write-Output '=== Сводка ==='
Write-Output ("Мастер-база: {0} строк; городов в мастере: {1}; строк без города: {2}" -f (Fmt $totalMaster), (Fmt $cityStats.Count), (Fmt $noCity))
Write-Output ("prices_export: {0} строк; уникальных ИНН: {1}; строк без ИНН: {2}" -f (Fmt $totalPrices), (Fmt $innCount.Count), (Fmt $emptyInn))
Write-Output ("Городов складов в prices_export: {0}; строк без ГородСклада: {1}" -f (Fmt $skladCount.Count), (Fmt $emptySklad))
Write-Output ("Позиций, привязанных к городу через ИНН мастера: {0}; не привязано (ИНН вне мастера / без города): {1}" -f (Fmt $posInnMatched), (Fmt ([long]$totalPrices - $emptyInn - $posInnMatched)))
if ($innsOrphans.Count -gt 0) {
    Write-Output ("ИНН вне мастера / без города: " + ($innsOrphans -join ', '))
}
$skladOnly = @($skladCount.Keys | Where-Object { -not $cityStats.ContainsKey($_) })
if ($skladOnly.Count -gt 0) {
    Write-Output ("Города из ГородСклада, которых нет в мастер-базе ({0}): {1}" -f $skladOnly.Count, ($skladOnly -join ', '))
} else {
    Write-Output 'Города из ГородСклада: все присутствуют в мастер-базе'
}
Write-Output ("Время выполнения: {0:N2} c" -f $sw.Elapsed.TotalSeconds)
