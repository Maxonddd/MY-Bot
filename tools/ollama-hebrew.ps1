# Creates "chatbot-he": aya-expanse:8b set up for the chatbot, and switches the bot to it.
#  - num_ctx 8192: room for the rules, five website passages and the conversation. Ollama's default is
#    2048-4096 tokens; Hebrew uses many tokens, and when the text is longer Ollama silently cuts the
#    BEGINNING (the rules and passages), which makes the bot answer "not found" or ignore its rules.
#  - temperature 0.2, top_p 0.9: steady answers that stick to the passages.
#  - repeat_penalty 1.1: no repeated phrases.
# Run:  powershell -ExecutionPolicy Bypass -File "$HOME\smart-website-chatbot\tools\ollama-hebrew.ps1"
$ErrorActionPreference = "Stop"
$base = if ($args.Count -gt 0) { $args[0] } else { "aya-expanse:8b" }
Write-Host "==> Making sure $base is downloaded"
ollama pull $base
$mf = Join-Path $env:TEMP "chatbot-he.Modelfile"
@"
FROM $base
PARAMETER num_ctx 8192
PARAMETER temperature 0.2
PARAMETER top_p 0.9
PARAMETER repeat_penalty 1.1
"@ | Set-Content -Path $mf -Encoding ascii
Write-Host "==> Creating the model chatbot-he"
ollama create chatbot-he -f $mf
$envFile = Join-Path (Split-Path $PSScriptRoot -Parent) ".env"
if (Test-Path $envFile) {
    $lines = Get-Content $envFile
    if ($lines -match '^OPENAI_MODEL=') {
        $lines = $lines -replace '^OPENAI_MODEL=.*$', 'OPENAI_MODEL=chatbot-he'
    } else {
        $lines += 'OPENAI_MODEL=chatbot-he'
    }
    $lines | Set-Content -Path $envFile -Encoding ascii
    Write-Host "==> .env now uses OPENAI_MODEL=chatbot-he"
}
Write-Host ""
Write-Host "Done. Close the bot window and start it again (start.bat)." -ForegroundColor Green
