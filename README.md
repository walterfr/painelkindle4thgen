# Painel e-ink no Kindle 4

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Kindle](https://img.shields.io/badge/Kindle-4%20Non--Touch-232F3E?logo=amazon&logoColor=white)](docs/JAILBREAK.md)
[![Firmware](https://img.shields.io/badge/firmware-4.0.0%E2%80%934.1.4-orange)](docs/JAILBREAK.md)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](servidor/requirements.txt)
[![Servidor](https://img.shields.io/badge/servidor-Windows%2010%2F11-0078D4?logo=windows&logoColor=white)](#2-servidor-no-pc-windows)
[![Last commit](https://img.shields.io/github/last-commit/walterfr/painelkindle4thgen)](https://github.com/walterfr/painelkindle4thgen/commits/main)
[![Stars](https://img.shields.io/github/stars/walterfr/painelkindle4thgen?style=flat&logo=github)](https://github.com/walterfr/painelkindle4thgen/stargazers)

[![Sponsor](https://img.shields.io/badge/sponsor-%E2%99%A5-ea4aaa?logo=githubsponsors)](https://github.com/sponsors/walterfr)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-apoiar-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/walterfr)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-apoiar-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/walterfr)

Transforma um **Kindle 4 Non-Touch** (2011) com jailbreak num painel de parede em paisagem: relógio, clima com previsão por hora, agenda do Google (com aniversários), a música tocando no PC com a capa do disco e as notificações do Windows.

O Kindle não roda nada pesado: o **PC renderiza tudo** e entrega por Wi-Fi um pacote com as imagens prontas até a próxima checagem (uma por minuto na tomada, uma a cada 2 min 30 s na bateria). O Kindle acorda pelo próprio relógio, troca a imagem e volta a dormir — a tela e-ink mantém a imagem sem gastar energia.

<p align="center"><img src="docs/painel.png" alt="Painel em paisagem com relógio, clima, música com capa, agenda e notificações" width="600" /></p>

## O que aparece

| Bloco | Fonte |
|---|---|
| Relógio e data | desenhados pelo servidor em cada imagem do minuto |
| Clima atual + 6 horas | [Open-Meteo](https://open-meteo.com) (grátis, sem chave; inclui UV, vento, sensação e previsão 7 dias) |
| Avisos oficiais (Tempo, Principal, Relógio) | [INMET](https://avisos.inmet.gov.br): o aviso mais grave em vigor na sua cidade ou, sem nenhum, o das próximas 24 h; só no Brasil. Conferido junto com o clima, a cada 30 min |
| Mar (Tempo) | ondas, temperatura da água e marés das próximas 24 h, só em cidade costeira; [Open-Meteo](https://open-meteo.com/en/docs/marine-weather-api). Estimativa por modelo: não usar para navegação |
| Agenda (14 dias) + Tarefas | Google Agenda iCal + `.ics` extras + `tarefas.md`; faixa de destaque (Em chamada / Pomodoro / Em N min) |
| Tocando agora + capa | controles de mídia do Windows: Spotify, YouTube Music/YouTube no Edge/Chrome, players |
| Notificações | central de notificações do Windows, agrupadas por app |
| Baterias Bluetooth | níveis reportados pelo Windows, atualizados a cada ~1 min |
| Tirinha (Jornal, opcional) | [XKCD](https://xkcd.com) (CC BY-NC) e/ou [Malvados](https://www.malvados.com.br), de André Dahmer (uso sem fins lucrativos, com crédito); uma do arquivo por hora |
| Modelo do relógio | mapa de dia e noite, clima ilustrado, números grandes ou hora por extenso; escolha em `/status`. O mapa é calculado no PC, sem internet; continentes do [Natural Earth](https://www.naturalearthdata.com) (domínio público) |
| Saúde do PC (Status) | CPU, RAM, GPU, última hora e programas com mais memória; gráficos só com o Kindle na tomada |
| Neste dia (Jornal) | fatos históricos da data, da [Wikipédia em português](https://pt.wikipedia.org) (CC BY-SA) |
| Progresso do ano (Semana) | um ponto por semana, desenhado pelo servidor |
| Sensor (opcional) | qualquer dispositivo via `POST /event` (`temp` e `umid` opcional) |
| Tela de foco (Pomodoro) | foguete da Terra à Lua com os minutos restantes, pausa de 5 min na chegada e contagem de focos do dia; inicie em `/status` ou na bandeja. Na tomada aparece na hora; na bateria, em até 5 min com o PC em uso |
| Painel web e bandeja | `/status` no navegador (preview, gráfico de bateria/autonomia, recado/Pomodoro, tarefas, config) + ícone na bandeja |

Sem música, o bloco some; sem notificações, a agenda ocupa a tela.

- **Modo noturno:** com o PC sem teclado/mouse há 20 min (e sem música tocando), a tela troca para "Modo noturno" e o Kindle dorme direto, checando a cada 30 min se o PC voltou. Na tomada não entra.
- **Sem conexão:** se o PC sumir, quando as imagens acabam aparece "Sem conexão com o PC desde HH:MM" e as tentativas se espaçam até 30 min.
- **Avisos no PC:** notificação do Windows se o Kindle passar 15 min do horário combinado sem aparecer ou se a bateria ficar abaixo de 20%.

## Como funciona

```
PC Windows (servidor Python)                              Kindle 4 (jailbreak)
 coletor 10 s: notificações + mídia do Windows             acorda a cada quadro (rtc1)
 Open-Meteo · Google Agenda (iCal)          Wi-Fi           mostra a imagem do minuto (eips)
 render 800x600 → girado 600x800  ── /pacote.tar ──▶        dorme (echo mem)
 1 PNG por minuto até a próxima checagem                   checa de novo quando o servidor mandar
```

O **servidor decide quando o Kindle volta a checar**: na bateria, 5 min com o PC em uso, 30 min com ele ocioso, 60 min de madrugada, e acorda na hora exata de um evento da agenda. Na tomada, checa a cada minuto.

Detalhes, decisões e tudo o que foi testado no aparelho: [docs/PLANO.md](docs/PLANO.md).

## Requisitos

- Kindle 4 Non-Touch, firmware **4.0.0 a 4.1.4** (Menu → Settings → Menu → Device Info).
- Wi-Fi **2.4 GHz WPA2** na mesma rede do PC.
- PC **Windows 10/11** sempre ligado e logado, com **Python 3.11+** e Git.
- Conta gratuita no [MobileRead](https://www.mobileread.com) para baixar o jailbreak.

## Instalação

### Jeito rápido: instalador do Windows

1. **Jailbreak no Kindle**: só a parte do jailbreak em [docs/JAILBREAK.md](docs/JAILBREAK.md) (SSH não é necessário). Configure a Wi-Fi no Kindle.
2. Baixe `KindlePainel-x.y.z-setup.exe` em **[Releases](https://github.com/walterfr/painelkindle4thgen/releases)** e rode (não pede administrador; só o firewall pede confirmação).
3. Informe o **endereço secreto iCal** da Google Agenda (opcional) e a **cidade** do clima.
4. Marque **"Instalar no Kindle agora pelo cabo USB"** com o Kindle conectado: o instalador copia o painel (já com o IP do PC e o token) e o `Update_painel_install.bin`.
5. Ejete o Kindle, desconecte e faça **Menu → Settings → Menu → Update Your Kindle**. Ele reinicia e o painel aparece ~2 min depois.

Depois: *Iniciar → Kindle Painel* tem **Instalar no Kindle (USB)** (repetir o passo 4), **Configuração** e a pasta com os logs. Dê ao PC um **IP fixo** (reserva no roteador): o Kindle guarda esse IP.

O instalador é gerado pelo GitHub Actions a cada release publicado ([release.yml](.github/workflows/release.yml)); localmente: `.\instalador\build.ps1 -Python .\servidor\.venv\Scripts\python.exe`.

### Instalação manual (desenvolvimento)

#### 1. Jailbreak e SSH no Kindle

Siga o passo a passo em **[docs/JAILBREAK.md](docs/JAILBREAK.md)**: jailbreak, USBNetwork com SSH pela Wi-Fi e chave SSH. No fim você deve conseguir:

```powershell
ssh -F kindle/ssh_config kindle
```

(copie `kindle/ssh_config.example` para `kindle/ssh_config` e troque `IP_DO_KINDLE`).

#### 2. Servidor no PC (Windows)

```powershell
git clone https://github.com/walterfr/painelkindle4thgen.git
cd painelkindle4thgen\servidor
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
copy config.example.json config.local.json
```

Edite `config.local.json`:

| Campo | O que colocar |
|---|---|
| `token` | segredo longo (gere com o comando abaixo); o Kindle usa o mesmo |
| `ical_url` | Google Agenda → Configurações → sua agenda → Integrar agenda → **Endereço secreto no formato iCal** |
| `ical_extras` | outros `.ics` (URL ou arquivo nesta pasta), ex.: `["aniversarios.ics"]` exportado do Google |
| `lat` / `lon` / `tz` | sua cidade e fuso horário (padrão: Fortaleza-CE, `America/Fortaleza`, `tz_offset: -3`) |
| `apps_ignorados` | apps cujas notificações não devem aparecer, ex.: `["UniGetUI"]` |
| `tarefas_arquivo` | arquivo Markdown de tarefas pendentes `- [ ] ...` (padrão: `tarefas.md`) |
| `rotacao` | `90` ou `270`, conforme o lado dos botões do Kindle |
| `pagina` | página padrão: `0` (principal), `1` (7 dias + agenda + tarefas), `2` (status + bateria), `3` (relógio e data) |
| `ota` / `bandeja` | atualização automática de `painel.sh` via Wi-Fi (`true`) e ícone na bandeja do Windows (`true`) |
| `ocioso_min` | minutos sem uso do PC para o modo noturno (padrão `20`) |
| `alerta_atraso` / `alerta_bateria` | avisos no PC: segundos de atraso (`900`) e % de bateria (`20`) |

```powershell
-join ((48..57)+(97..122) | Get-Random -Count 32 | % {[char]$_})
```

> `config.local.json`, `*.ics` e logs ficam fora do Git — o endereço iCal dá acesso de leitura à sua agenda.

Teste e veja a prévia no navegador (`http://localhost:8080/painel.png?t=SEU_TOKEN&preview=1`):

```powershell
.\.venv\Scripts\python test_servidor.py
.\.venv\Scripts\python servidor.py
```

Na primeira execução o Windows pode pedir permissão de **acesso às notificações** (Configurações → Privacidade → Notificações).

Libere a porta só na rede privada (como administrador) e registre o início automático ao fazer logon:

```powershell
New-NetFirewallRule -DisplayName "Kindle Painel" -Direction Inbound -Protocol TCP -LocalPort 8080 -Profile Private -Action Allow
```

```powershell
.\instalar_tarefa.ps1
```

Dê ao PC um **IP fixo** (reserva DHCP no roteador, ou IP manual fora da faixa do DHCP) — é nele que o Kindle busca o painel.

#### 3. Painel no Kindle

Na pasta do projeto, crie `kindle\config.sh` a partir de `kindle\config.example.sh` (IP do PC e o mesmo token) e envie os arquivos. O `cmd /c ... <` envia byte a byte — o Kindle exige quebras de linha Unix:

```powershell
ssh -F kindle/ssh_config kindle "mkdir -p /mnt/us/painel"
```

```powershell
cmd /c 'ssh -F kindle/ssh_config kindle "cat > /mnt/us/painel/painel.sh" < kindle\painel.sh'
```

```powershell
cmd /c 'ssh -F kindle/ssh_config kindle "cat > /mnt/us/painel/config.sh" < kindle\config.sh'
```

```powershell
cmd /c 'ssh -F kindle/ssh_config kindle "cat > /mnt/us/painel/painel.init" < kindle\painel.init'
```

Instale o início automático no boot (o sistema do Kindle fica gravável só durante a cópia):

```powershell
ssh -F kindle/ssh_config kindle "/usr/sbin/mntroot rw; cp /mnt/us/painel/painel.init /etc/init.d/painel; chmod 755 /etc/init.d/painel; ln -sf ../init.d/painel /etc/rc5.d/S99painel; sync; /usr/sbin/mntroot ro"
```

Inicie agora (ou reinicie o Kindle — o painel sobe 90 s após ligar):

```powershell
ssh -F kindle/ssh_config kindle "/sbin/start-stop-daemon -S -b -x /bin/sh -- /mnt/us/painel/painel.sh"
```

## Uso

| Quero… | Como |
|---|---|
| Ver o que o Kindle está fazendo | `ssh -F kindle/ssh_config kindle "tail /mnt/us/painel/log.txt"` (na tomada; na bateria ele dorme) |
| Parar o painel e voltar ao Kindle normal | `ssh -F kindle/ssh_config kindle "touch /tmp/PARAR"` |
| Desligar de vez (inclusive no boot) | criar o arquivo `painel/DESLIGADO` no pendrive do Kindle |
| Emergência (Kindle preso no painel) | segure o botão por 20 s; nos 90 s após ligar ele é um Kindle normal — conecte no PC e crie `painel/DESLIGADO` |
| Remover o início automático | apagar `/etc/init.d/painel` e `/etc/rc5.d/S99painel` (com `mntroot rw`) |
| Ver a bateria ao longo do tempo | `servidor\bateria.log` |
| Painel web de status e controle | `http://localhost:8080/status?t=SEU_TOKEN` (ou clique duplo no ícone da bandeja) |
| Mandar temperatura/umidade de um sensor | `POST /event` com header `X-Token` e `{"tipo":"sensor","nome":"Sala","temp":24.5,"umid":62}` |
| Mandar recado ou Pomodoro | `POST /event` com `{"tipo":"recado","texto":"...","duracao":1800}` ou `{"tipo":"pomodoro","minutos":25}` |

## Problemas conhecidos e soluções

- **SSH recusa a chave**: o Dropbear do USBNetwork é de 2015 — use RSA e as opções de `kindle/ssh_config.example`. `authorized_keys` tem de ser **arquivo**, não pasta.
- **Kindle não aparece na rede**: em economia de energia ele não responde a ping/ARP; use IP fixo. Redes mesh/isoladas podem impedir o PC de alcançá-lo.
- **Wi-Fi não volta depois de dormir**: não use `lipc-set-prop com.lab126.cmd wirelessEnable` com o framework parado — a Wi-Fi volta sozinha em ~11 s.
- **Kindle dorme e não acorda**: use o alarme do `rtc1` (`/sys/class/rtc/rtc1/wakealarm`), não o `mxc_rtc` usado pelo kindle-dash.
- Diagnóstico de sono/Wi-Fi: `kindle/exp_wifi.sh`.

## Apoie o projeto

O projeto é gratuito e de código aberto. Se ele te ajudou, considere apoiar o desenvolvimento — qualquer contribuição ajuda a manter e melhorar o projeto:

- ❤️ [GitHub Sponsors](https://github.com/sponsors/walterfr)
- ☕ [Ko-fi](https://ko-fi.com/walterfr)
- ☕ [Buy Me a Coffee](https://buymeacoffee.com/walterfr)

### Pix (Brasil)

Escaneie o QR code no app do seu banco, ou use a chave **copia e cola** abaixo:

<img src="docs/pix-qr.png" alt="QR Code Pix" width="200" />

```
00020101021126400014br.gov.bcb.pix0118walterfr@gmail.com5204000053039865802BR5915WALTER REBOUCAS6009FORTALEZA62070503***63045603
```

## Créditos

Ideias e referências: [kindle-dash](https://github.com/pascalw/kindle-dash) (ciclo de sono no K4), [tela-eink-tocando-agora](https://github.com/rolandinhobr/tela-eink-tocando-agora) e [now-playing](https://github.com/maurocastermans/now-playing) (capa com dithering, título que se ajusta), [glmatt/kindle4-weather-station](https://github.com/glmatt/kindle4-weather-station), a comunidade do [MobileRead](https://www.mobileread.com) e NiLuJe (jailbreak, USBNetwork, FBInk). Clima por [Open-Meteo](https://open-meteo.com).

## Licença

MIT. Veja o arquivo [LICENSE](LICENSE).
