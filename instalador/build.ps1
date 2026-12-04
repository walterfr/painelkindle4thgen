# Gera o instalador: PyInstaller (KindlePainel.exe + dependências) e Inno Setup (setup .exe).
# Local:  .\instalador\build.ps1 -Python .\servidor\.venv\Scripts\python.exe
# CI:     .\instalador\build.ps1 -Versao 1.2.0   (GitHub Actions, ver .github/workflows/release.yml)
param([string]$Python = "python", [string]$Versao = "0.0.0")
$ErrorActionPreference = 'Stop'
$aqui = $PSScriptRoot
$raiz = Split-Path $aqui

& $Python -m PyInstaller --noconfirm --clean --noconsole --onedir --name KindlePainel `
    --distpath "$aqui\dist" --workpath "$aqui\build" --specpath "$aqui\build" `
    --paths "$raiz\servidor" --collect-submodules winrt "$raiz\servidor\servidor.py"
if ($LASTEXITCODE) { throw "PyInstaller falhou" }

$iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $iscc) {
    $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
              "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $iscc) { throw "Inno Setup 6 não encontrado (winget install JRSoftware.InnoSetup)" }
& $iscc /Qp "/DVersao=$Versao" "$aqui\KindlePainel.iss"
if ($LASTEXITCODE) { throw "Inno Setup falhou" }
Get-ChildItem "$aqui\saida\*.exe" | Select-Object Name, Length
