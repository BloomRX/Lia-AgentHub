@echo off
setlocal
set "repo=%~dp0.."
set "python=%repo%\.venv\Scripts\python.exe"
if not exist "%python%" (
  echo Prepare o ambiente .venv do checkout conforme a documentacao da previa.
  pause
  exit /b 1
)
set "PYTHONPATH=%repo%\src"
set "preview=%repo%\.devhome\preview-agenthub"
set "WEBVIEW2_USER_DATA_FOLDER=%preview%\webview"
"%python%" -c "import webview; from lia_agenthub.adapters.platform_check import detect_webview2; raise SystemExit(0 if detect_webview2().available else 1)"
if errorlevel 1 (
  echo Esta previa requer pywebview no ambiente do checkout e WebView2 no Windows.
  pause
  exit /b 1
)
"%python%" -m lia_agenthub --home "%preview%\hub"
set "result=%errorlevel%"
if not "%result%"=="0" pause
exit /b %result%
