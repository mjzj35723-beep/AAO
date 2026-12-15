@echo off
setlocal
cd /d "%~dp0"
python webmall_lite\server.py --host 127.0.0.1 --port 8787 --benchmark-dir "%~dp0" --stage-isolated-disclosure
