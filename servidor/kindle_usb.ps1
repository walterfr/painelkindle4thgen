# Instala o painel no Kindle 4 pelo cabo USB (o Kindle aparece como pendrive "Kindle").
# Copia painel\painel.sh, painel\config.sh (IP deste PC + token) e Update_painel_install.bin.
# Depois: ejetar o Kindle e Menu → Settings → Menu → Update Your Kindle (requer o jailbreak).
param([switch]$Pausar)  # o instalador passa -Pausar para a janela não sumir
$ErrorActionPreference = 'Stop'
function Sair($msg, $cor = 'Red') {
    Write-Host $msg -ForegroundColor $cor
    if ($Pausar) { Read-Host "`nEnter para fechar" | Out-Null }
    exit [int]($cor -eq 'Red')
}
function Gravar-LF($arq, $texto) {  # Kindle (busybox sh) não aceita CRLF nem BOM
    [IO.File]::WriteAllText($arq, $texto.Replace("`r`n", "`n"), [Text.UTF8Encoding]::new($false))
}

$dir = $PSScriptRoot
# instalado: {app}\kindle\...   repositório: servidor\..\kindle\... e kindle\pacote\...
$fontes = if (Test-Path "$dir\kindle\painel.sh") { "$dir\kindle" } else { "$dir\..\kindle" }
$bin = @("$fontes\Update_painel_install.bin", "$fontes\pacote\Update_painel_install.bin") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
$cfgArq = "$dir\config.local.json"
# logo após instalar, o servidor acabou de subir e gera o token na primeira execução
for ($i = 0; $i -lt 20 -and -not ((Test-Path $cfgArq) -and (Get-Content $cfgArq -Raw) -match '"token"'); $i++) { Start-Sleep 1 }
if (-not (Test-Path $cfgArq)) { Sair "Falta $cfgArq (o servidor ainda não rodou)." }
$cfg = Get-Content $cfgArq -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $cfg.token) { Sair "Sem token em $cfgArq (o servidor ainda não rodou)." }
$porta = if ($cfg.porta) { $cfg.porta } else { 8080 }

$kindle = Get-Volume | Where-Object { $_.DriveLetter -and (
        $_.FileSystemLabel -eq 'Kindle' -or (
        (Test-Path "$($_.DriveLetter):\documents") -and (Test-Path "$($_.DriveLetter):\system"))) } |
    Select-Object -First 1
if (-not $kindle) { Sair "Kindle não encontrado. Ligue o cabo USB e espere ele aparecer como unidade." }
$raiz = "$($kindle.DriveLetter):\"

# IP deste PC na rede (interface da rota padrão). Reserve-o no roteador ou fixe-o: o Kindle grava este IP.
$rota = Get-NetRoute -DestinationPrefix 0.0.0.0/0 -ErrorAction SilentlyContinue | Sort-Object RouteMetric | Select-Object -First 1
$ip = if ($rota) { (Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $rota.InterfaceIndex -ErrorAction SilentlyContinue | Select-Object -First 1).IPAddress } else { $null }
if (-not $ip) { Sair "Não achei o IP deste PC na rede." }

New-Item -ItemType Directory -Force "$raiz\painel" | Out-Null
Gravar-LF "$raiz\painel\painel.sh" (Get-Content "$fontes\painel.sh" -Raw -Encoding UTF8)
Gravar-LF "$raiz\painel\config.sh" "SERVIDOR=http://${ip}:$porta`nSERVIDORES=`"http://${ip}:$porta http://$($env:COMPUTERNAME):$porta`"`nTOKEN=$($cfg.token)`n"
Copy-Item $bin "$raiz\Update_painel_install.bin" -Force

Sair @"
Pronto: arquivos copiados para o Kindle ($raiz), servidor em http://${ip}:$porta

Agora no Kindle:
  1. Ejete o Kindle no Windows e desconecte o cabo.
  2. Menu > Settings > Menu > Update Your Kindle > OK.
  3. Ele reinicia; o painel aparece ~2 min depois (Wi-Fi precisa estar configurada no Kindle).
"@ 'Green'
