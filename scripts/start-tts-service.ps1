$root = "D:\AIchatbot"
$python = Join-Path $root ".venv\Scripts\python.exe"
$service = Join-Path $root "src\plugins\ai_chat\tts_service.py"
if (-not (Test-Path -LiteralPath $python)) { Write-Host "Project python was not found: $python"; exit 1 }
if (-not (Test-Path -LiteralPath $service)) { Write-Host "TTS service script was not found: $service"; exit 1 }
Set-Location -LiteralPath $root
& $python $service
