@echo off
rem Added in the MiniSkydive-DeepSeek fork on 2026-12-22.
rem Relaunch MiniSkydive with Administrator rights (UAC prompt).
rem Required when driving games/apps that run elevated: Windows UIPI blocks
rem simulated mouse/keyboard input from a normal-integrity process.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~dp0start_windows.bat' -Verb RunAs"
