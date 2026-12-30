@echo off
title Install Japanese OCR Translator
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
for %%v in (3.13 3.12 3.11 3.10) do (
  py -%%v -c "" >nul 2>nul && (
    py -%%v install.py %*
    goto end
  )
)
python install.py %*
:end
pause
