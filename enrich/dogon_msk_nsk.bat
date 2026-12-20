@echo off
rem Dogon: discovery NSK(all) + MSK(offset %1) -> llm -> rebuild
cd /d %~dp0
..\.venv\Scripts\python.exe -X utf8 dogon_msk_nsk.py %1
