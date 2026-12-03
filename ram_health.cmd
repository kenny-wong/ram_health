@echo off
rem RAM Health on Windows. Usage: ram_health [start|stop|restart|status|version|open|run|log|install|uninstall]
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0ram_health.ps1" %*
