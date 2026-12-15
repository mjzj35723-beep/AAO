$ErrorActionPreference = 'Stop'
$bench = Split-Path -Parent $MyInvocation.MyCommand.Path
python (Join-Path $bench 'webmall_lite/server.py') --host 127.0.0.1 --port 8787 --benchmark-dir $bench --stage-isolated-disclosure
