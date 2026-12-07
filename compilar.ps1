# Gera o executável do RomLoom e valida o resultado com o autoteste.
# Uso:  .\compilar.ps1            (pasta com o .exe, abre mais rápido)
#       .\compilar.ps1 -UmArquivo (um único .exe, abre mais devagar)
param([switch]$UmArquivo)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    python -m venv .venv
}
& $python -m pip install --quiet -r requirements.txt
if ($LASTEXITCODE) { throw "Falha ao instalar as dependências." }

$modo = if ($UmArquivo) { "--onefile" } else { "--onedir" }
& $python -m PyInstaller --noconfirm --clean --windowed $modo `
    --name "RomLoom" `
    --distpath dist --workpath build --specpath build `
    --paths $PSScriptRoot `
    gerenciador.py
if ($LASTEXITCODE) { throw "Falha ao gerar o executável." }

$exe = if ($UmArquivo) { "dist\RomLoom.exe" } else { "dist\RomLoom\RomLoom.exe" }
$relatorio = Join-Path $env:TEMP "romloom-autoteste.txt"
Remove-Item $relatorio -ErrorAction SilentlyContinue
$teste = Start-Process -FilePath $exe -ArgumentList "--selftest", "`"$relatorio`"" -Wait -PassThru
if (Test-Path $relatorio) { Get-Content $relatorio }
if ($teste.ExitCode -ne 0) { throw "O autoteste do executável falhou (veja $relatorio)." }
Write-Host "`nExecutável validado: $((Resolve-Path $exe).Path)"
