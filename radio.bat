@echo off
rem 网易云随心听 · 桌面端（原生窗口 + 托盘 + 全局快捷键）
cd /d "%~dp0"
where pythonw >nul 2>nul
if errorlevel 1 (
  python NcmRadio.pyw %*
) else (
  start "" pythonw NcmRadio.pyw %*
)
