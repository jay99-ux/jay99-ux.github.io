@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "%~dp0setup.ps1" (
  echo.
  echo [!] setup.ps1 not found. Please EXTRACT the zip first, then run install.bat inside the extracted folder.
  echo [!] 압축을 먼저 풀고, 풀린 폴더 안의 install.bat 을 실행하세요.
  echo.
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
if errorlevel 1 (
  echo.
  echo [!] 오류가 났어요. 위 메시지를 캡처해서 보내 주세요.
  pause
)
