@echo off
rem Stops only TradeBot's own two processes.
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'python.exe' -and $_.CommandLine -match 'app\.api\.main:app --port 8100') -or ($_.Name -eq 'node.exe' -and $_.CommandLine -match 'next start -p 3000') -or ($_.Name -eq 'node.exe' -and $_.CommandLine -match 'TradeBot\\options-mcp') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Write-Host 'TradeBot stopped.'"
