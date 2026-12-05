# Gera o instalador: PyInstaller (KindlePainel.exe + dependências) e Inno Setup (setup .exe).
# Local:  .\instalador\build.ps1 -Python .\servidor\.venv\Scripts\python.exe
# CI:     .\instalador\build.ps1 -Versao 1.2.0   (GitHub Actions, ver .github/workflows/release.yml)
param([string]$Python = "python", [string]$Versao = "0.0.0")
$ErrorActionPreference = 'Stop'
$aqui = $PSScriptRoot
$raiz = Split-Path $aqui

# VERSIONINFO do KindlePainel.exe (mesma $Versao do Inno Setup); números exigem 4 partes inteiras.
$n = @([regex]::Matches($Versao, '\d+') | Select-Object -First 4 | ForEach-Object { [int]$_.Value })
while ($n.Count -lt 4) { $n += 0 }
$tupla = $n -join ', '
New-Item -ItemType Directory -Force "$aqui\build" | Out-Null
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($tupla), prodvers=($tupla)),
  kids=[StringFileInfo([StringTable('041604B0', [
    StringStruct('CompanyName', 'Kindle Painel'),
    StringStruct('FileDescription', 'Kindle Painel'),
    StringStruct('FileVersion', '$Versao'),
    StringStruct('InternalName', 'KindlePainel'),
    StringStruct('OriginalFilename', 'KindlePainel.exe'),
    StringStruct('ProductName', 'Kindle Painel'),
    StringStruct('ProductVersion', '$Versao')])]),
    VarFileInfo([VarStruct('Translation', [0x0416, 1200])])]
)
"@ | Set-Content -Encoding utf8 "$aqui\build\versao.txt"

& $Python -m PyInstaller --noconfirm --clean --noconsole --onedir --name KindlePainel `
    --version-file "$aqui\build\versao.txt" `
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
