@echo off
rem One-click launcher for Windows.
setlocal enabledelayedexpansion
cd /d "%~dp0"

if exist ".env" (
  for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
    set "line=%%A"
    if not "!line:~0,1!"=="#" if not "%%A"=="" set "%%A=%%B"
  )
)

if not exist "models.json" if "%VLM_MODELS%"=="" (
  echo 缺少模型配置：请复制 models.example.json 为 models.json 并填入你的模型名称。
  exit /b 2
)

if "%VLM_API_BASE_URL%"=="" (
  echo 缺少接口配置：请复制 .env.example 为 .env 并填入 VLM_API_BASE_URL。
  exit /b 2
)

if "%VLM_API_KEY%"=="" (
  echo 缺少凭据：请在 .env 中填入 VLM_API_KEY。
  exit /b 2
)

py -3 -m pip install --quiet -r requirements.txt
py -3 -u screen_solver_server.py %*
