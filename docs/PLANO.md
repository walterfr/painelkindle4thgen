# Kindle 4 — Painel de Notificações (Planejamento)

Data: 2026-11-29

## 1. Hardware alvo (Kindle 4 Non-Touch, codinome "yoshi")

| Item | Valor | Impacto |
|---|---|---|
| Tela | 600×800, 16 tons de cinza, e-ink, sem luz | Layout alto contraste, sem cor, ler só com luz ambiente |
| SoC / RAM | Freescale i.MX50 800 MHz / 256 MB | Não roda navegador moderno; renderizar fora do Kindle |
| Wi-Fi | 2.4 GHz b/g/n, WPA2 | Rede 5 GHz / WPA3-only não conecta |
| Entrada | 5 direções + botões, sem touch | Painel só leitura (troca de página no máximo) |
| Firmware | 4.0.0 – 4.1.4 | Jailbreak oficial da comunidade cobre toda essa faixa |

## 2. Decisão: alterar firmware/SO ou não?

| Opção | O que é | Veredito |
|---|---|---|
| **A. Jailbreak + scripts no firmware original** | Instala dev key, USBNetwork (SSH). Para o framework do Kindle e desenha PNG com `eips`/FBInk | **Escolhida.** Testada há 10+ anos, reversível, todos os projetos de referência usam |
| B. postmarketOS / kernel mainline | Linux mainline no i.MX50 | **Descartar.** Patches de 2025/26 só bootam console serial + eMMC; driver e-ink não funciona ainda |
| C. fread.ink / firmware custom | Distro própria com kernel vendor | **Descartar.** Só "pisca pixels", sem gráficos reais, abandonado |
| D. Navegador experimental do Kindle | Abre página web no browser nativo | **Descartar.** WebKit antigo, sem controle de refresh, gasta bateria, barra do sistema aparece |

Conclusão: **não mexer em firmware/SO**. Kindle vira "monitor burro": recebe PNG 600×800 e desenha. Toda lógica fica num servidor.

## 3. Projetos de referência

| Repo | Usa | Aproveitar |
|---|---|---|
| [pascalw/kindle-dash](https://github.com/pascalw/kindle-dash) | K4 NT, testado só nele. Shell + PNG do servidor + suspensão RTC | **Base do cliente Kindle**: script de wake/Wi-Fi/download/`eips`/sleep |
| [glmatt/kindle4-weather-station](https://github.com/glmatt/kindle4-weather-station) | K4 NT, FBInk, relógio + clima + previsão | Layout de relógio/clima e uso de FBInk no K4 (GPL-3.0) |
| [sibbl/hass-lovelace-kindle-4](https://github.com/sibbl/hass-lovelace-kindle-4) | K4 + Home Assistant, screenshot de Lovelace | Se usar Home Assistant: render pronto via screenshot |
| [sibbl/hass-lovelace-kindle-screensaver](https://github.com/sibbl/hass-lovelace-kindle-screensaver) | Servidor Puppeteer que gera PNG de dashboard HA | Servidor de render HTML→PNG em grayscale |
| [cryptomilk/hass-eink-dashboard](https://github.com/cryptomilk/hass-eink-dashboard) | Componente HA, PNG via templates SVG (WIP) | Ideia de render por SVG, sem Chromium |
| [HimbeersaftLP/KindleDashboard](https://github.com/HimbeersaftLP/KindleDashboard) | Dashboard JS no browser do Kindle | Contra-exemplo (opção D) |
| [FBInk (NiLuJe)](https://github.com/NiLuJe/FBInk) | Lib/CLI de desenho no framebuffer; autor usa K4 | Texto/imagem com refresh parcial por região |
| [MobileRead wiki – Kindle4NTHacking](https://wiki.mobileread.com/wiki/Kindle4NTHacking) | Jailbreak, USBNetwork, KUAL | Guia de instalação |

## 4. Arquitetura proposta

```
            Servidor (PC Windows sempre ligado)                         Kindle 4
 ┌────────────────────────────────────────────────┐   Wi-Fi/PNG   ┌──────────────┐
 │ coletor (10 s): central de notificações do     │ ────────────▶ │ eips -g      │
 │   Windows + controles de mídia (Spotify, Edge, │               │ (tela cheia) │
 │   Chrome, players)                             │               │              │
 │ Open-Meteo (clima) · Google Agenda (iCal)      │               │ fbink relógio│
 │ render 600x800 grayscale PNG · /hash · /event  │               │ (parcial/min)│
 └────────────────────────────────────────────────┘               └──────────────┘
```

### 4.1 Kindle (cliente) — quase zero código
- Jailbreak + USBNetwork (SSH via Wi-Fi) + FBInk.
- **Toda comunicação Kindle ↔ PC via Wi-Fi.** Apesar do nome, USBNetwork também abre SSH pela Wi-Fi (ativar `USE_WIFI` no `usbnet/etc/config`). Cabo USB só na instalação (copiar arquivos do jailbreak como pendrive) e depois apenas para energia.
- IP fixo para o Kindle também (reserva DHCP), para o PC achar ele por SSH.
- Script de boot: para framework (`/etc/init.d/framework stop`), impede screensaver (`lipc-set-prop com.lab126.powerd preventScreenSaver 1`).
- **Modo bateria (padrão)** — ciclo baseado no kindle-dash:
  1. `rtcwake -m mem` acorda **a cada 1 min** só para redesenhar o relógio com FBInk (refresh parcial, Wi-Fi desligado, ~1 s acordado).
  2. **A cada N min (adaptativo, ver §5.1)**: liga Wi-Fi → `GET /hash` → se mudou, baixa `painel.png` → `eips -g` → sincroniza hora → desliga Wi-Fi → dorme até o próximo horário que o servidor mandou.
  3. **Botão liga/desliga** acorda o Kindle → checagem imediata ("atualizar agora").
  4. Full refresh a cada ~10 trocas de imagem (tira ghosting).
- **Modo tomada (automático)**: se detectar carregando (`lipc-get-prop com.lab126.powerd isCharging`), não suspende, Wi-Fi fica ligado e checa `/hash` a cada 10 s → notificação/música quase ao vivo.
- Fuso: `TZ=America/Fortaleza` (UTC−3, sem horário de verão).

### 4.2 Servidor — único lugar com lógica (PC Windows sempre ligado)
- Python + Pillow (render direto, leve). Recomendação: **Pillow**; PC aguenta HTML + Chromium headless (Playwright) se layout ficar difícil.
- Rodar como tarefa no Agendador de Tarefas do Windows (**"ao fazer logon"** — precisa da sessão do usuário para ler notificações/mídia; reiniciar se falhar). Sem Docker.
- IP fixo para o PC (reserva DHCP no roteador) — Kindle aponta para ele.
- Regra no Firewall do Windows liberando a porta só para rede **Privada**.
- Endpoints: `POST /event` (sensor), `GET /painel.png`, `GET /hash`.
- Fontes de dados:
  - **Temperatura/clima**: Open-Meteo, **Fortaleza-CE** (lat −3.7319, lon −38.5267, `timezone=America/Fortaleza`), grátis, sem chave, **a cada 30 min**.
  - **Sensor opcional**: qualquer dispositivo faz `POST /event {"tipo":"sensor","nome":"Sala","temp":24.5}` (ex.: ESP32 + DHT22/BME280). Sem dado de sensor → bloco some do layout. Nada a construir agora; só o endpoint aceitar o tipo.
  - **Notificações (decisão 2026-11-29: do PC, não do celular)**: `UserNotificationListener` do Windows lê a central de notificações (apps + sites no navegador). Funciona em Python sem empacotar (testado). 5 mais novas; notificação dispensada no PC some do painel. `apps_ignorados` na config filtra ruído.
  - **Tocando agora**: `GlobalSystemMediaTransportControlsSessionManager` do Windows — mesma fonte do controle de volume/mídia do Windows: Spotify, YouTube/YouTube Music no Edge/Chrome, players. Prefere a sessão que está tocando.
  - **Tarefas/agenda: Google Agenda** via "Endereço secreto no formato iCal" (Agenda → Configurações → sua agenda → Integrar agenda). Sem OAuth, sem projeto no Google Cloud. Servidor baixa o `.ics` a cada 15 min; `icalendar` + `recurring_ical_events` expandem eventos recorrentes. Mostra próximos eventos de hoje/amanhã e usa o horário do próximo para `proxima_em` (§5.1).
    - Endereço secreto = senha de leitura da agenda: guardar em `config.local` fora do Git, nunca no código.
    - Limite: iCal secreto tem atraso de alguns minutos a horas no Google para refletir mudanças. Se incomodar, trocar para API do Google Calendar com OAuth.

### 4.3 ~~App Android~~ — descartado
Notificações e música vêm do PC; servidor já roda nele → sem app, sem rede extra.

## 5. Energia — decisão importante

Decisão (2026-11-29): **Kindle fica na bateria** a maior parte do tempo. Wi-Fi é o maior consumo; relógio local quase não gasta.

Estimativa grosseira (bateria ~890 mAh, ~20 s de Wi-Fi por checagem, ~150 mA) — **medir na prática**:

| Intervalo de checagem (N) | Atraso de notificação/música | Autonomia estimada |
|---|---|---|
| 5 min fixo | até 5 min | ~3–4 dias |
| 30 min fixo | até 30 min | ~2–3 semanas |
| **Adaptativo 30 ↔ 5 min (escolhido)** | 5 min quando há atividade; até 30 min no 1º evento após período parado | ~1–2 semanas, depende do uso |
| Na tomada | ~10 s | infinita |

### 5.1 Intervalo adaptativo (decisão 2026-11-29)

**Limite físico:** servidor **não consegue acordar** o Kindle suspenso. No suspend o Wi-Fi está desligado e o K4 não tem wake-on-LAN; só acorda por alarme RTC, botão ou cabo USB. Então "acordar quando chegar notificação" vira: **servidor decide quando será a próxima checagem**, e encurta o intervalo quando há atividade.

Resposta de `GET /hash`: `{"hash": "...", "proxima_em": 300}` — Kindle obedece `proxima_em` (segundos).

Regras no servidor (valores ajustáveis num arquivo de config):

| Situação | `proxima_em` |
|---|---|
| Música tocando agora | 5 min (enquanto tocar) |
| Notificação nova nos últimos 30 min | 5 min |
| Tarefa/agenda começando nos próximos 30 min | até o horário dela (acorda na hora certa) |
| Madrugada (00h–06h), sem atividade | 60 min |
| Parado | 30 min |

- Agenda é o único caso sem atraso: servidor sabe o horário antes e manda o Kindle acordar exatamente nele.
- Notificação/música: atraso só no **primeiro** evento depois de um período parado (até 30 min); depois disso fica em 5 min.
- Pressa? Apertar o botão liga/desliga → atualiza na hora.
- Se precisar de tempo real na bateria: Wi-Fi sempre ligado sem suspensão. Autonomia cai para ~1–2 dias. Não recomendado.

Consequência: "tocando agora" na bateria fica atrasado — mostrar com horário ("às 14:20") em vez de fingir que é ao vivo. Notificações acumulam no servidor e aparecem todas na próxima checagem.

Calibração: Kindle reporta % bateria em `/hash`; servidor guarda histórico → ajustar N com dados reais.

## 6. Layout — paisagem 800×600 (decisão 2026-11-29)

Servidor desenha em 800×600 e gira (`rotacao` 90/270 na config) para os 600×800 nativos antes de entregar. Preview no navegador: `/painel.png?t=...&preview=1`.

```
┌───────────────────────┬────────────────────────────────┐
│ 14:00   (Kindle)      │ 29°  Poucas nuvens             │
│ domingo, 29 de nov.   │      máx/mín · chuva hoje 40%  │
│ Sala 24.5°C · Kindle% │ 15h 16h 17h 18h 19h 20h (°, %) │
├───────────────────────┴────────────────────────────────┤
│ [capa 176×176]  Tocando · Spotify · 14:00              │  some se nada toca
│ 16 cinzas,      Título (fonte 44→28, até 2 linhas)     │
│ Floyd-Steinberg Artista / Álbum                        │
├───────────────────────┬────────────────────────────────┤
│ Agenda                │ Notificações (1 linha por app) │
│ Hoje 15:00 Reunião    │ Edge (3) ProfHistória: …       │
│ qua 02/12 10:00 …     │ WhatsApp Ana: tudo bem?        │
└───────────────────────┴────────────────────────────────┘
```

Ideias tiradas de [rolandinhobr/tela-eink-tocando-agora](https://github.com/rolandinhobr/tela-eink-tocando-agora) e [maurocastermans/now-playing](https://github.com/maurocastermans/now-playing) (ambos MIT; eles identificam a música por microfone + Shazam, não aplicável aqui):
- Dithering Floyd-Steinberg só na capa, no tamanho final, para a paleta da tela (aqui 16 cinzas); texto fica preto puro.
- Clarear sombras (gamma ~0.85) antes do dithering — capa escura não vira borrão.
- Título com fonte que diminui até caber em N linhas.

**Impacto no relógio local (Fase 2):** em paisagem a hora precisa ser desenhada girada na área `RELOGIO` (x 24–376, y 8–118 em paisagem). FBInk **não** gira texto por software no Kindle (README do FBInk) → o Kindle guarda 11 imagens prontas (0–9 e ":") já giradas, baixadas do servidor uma vez, e cola com `fbink -g`.

## 7. Fases

| Fase | Entrega | Verificação |
|---|---|---|
| 0. Preparar Kindle | ✔ (2026-11-29) Jailbreak, USBNetwork 0.57 com SSH só Wi-Fi no boot, chave RSA. IP fixo por reserva DHCP (valores reais em `LOCAL.md`, fora do Git). Em roteador secundário/mesh com isolamento o Kindle não foi alcançável; na rede 2.4 GHz do roteador principal funcionou. `ssh -F kindle/ssh_config kindle`. Painel desenhado com `/usr/sbin/eips -g`. Passo a passo em [JAILBREAK.md](JAILBREAK.md) | `ssh root@kindle` funciona; `eips -g teste.png` mostra imagem |
| 1. Painel estático | ✔ Servidor pronto em `servidor/` (2026-11-29). Falta: Kindle baixar e desenhar, contraste na tela real | PNG aparece; contraste ok na tela real |
| 2. Ciclo de bateria | ✔ (2026-11-29) `kindle/painel.sh`: servidor manda um PNG por minuto (hora já desenhada) em `/pacote.tar`; Kindle acorda por RTC a cada minuto, Wi-Fi só para baixar; na tomada fica acordado e baixa a cada minuto. Testado na tela real. Pendente: medir autonomia (`servidor/bateria.log`) | Hora certa por 24 h; % bateria registrada no servidor |
| 3. Coletor Windows | ✔ Notificações + mídia do PC no servidor (2026-11-29). Falta: testar mídia tocando de verdade | Notificação aparece no Kindle na próxima checagem (≤ N min; ~10 s na tomada) |
| 4. Robustez | ✔ (2026-11-30) Kindle: `/etc/init.d/painel` + `/etc/rc5.d/S99painel` (instalado com `/usr/sbin/mntroot rw/ro`), espera 90 s e inicia via `start-stop-daemon`; testado com reboot real. PC: tarefa "Kindle Painel" (`servidor/instalar_tarefa.ps1`), logon, `pythonw`, reinicia se cair, log em `servidor/servidor.log`. Wi-Fi nunca é desligada pelo script (religar não reconectava). Pendente: confirmar ciclo de bateria noturno com a correção da Wi-Fi | Tirar da tomada/Wi-Fi e voltar → painel se recupera sozinho |
| 5. Opcional | ✔ (2026-12-04) Sensor com umidade (`POST /event`), recado/Pomodoro, tarefas (`tarefas.md`), detecção de chamada (Win32 ConsentStore), clima estendido (UV/vento/sensação/pôr do sol/7 dias), fuso configurável, múltiplas páginas (0/1/2) + `waitforkey`, painel web `/status`, bandeja Win32, OTA de `painel.sh` e fallback `SERVIDORES`. Pendente: validar `waitforkey` e OTA na tela real do Kindle | — |

## 8. Riscos

- **Firmware**: 4.1.4 é a última versão do K4 e está coberta pelo jailbreak. Não há update que quebre.
- **Suspensão falha**: Wi-Fi/USB ativos bloqueiam `rtcwake` (relato MobileRead) → desligar Wi-Fi antes de dormir; testar na Fase 2. Plano B: `sleep` sem suspensão (autonomia cai para ~dias).
- **K4 não tem `rtcwake`** (testado). Resolvido como o kindle-dash: segundos em `/sys/devices/platform/mxc_rtc.0/wakeup_enable` + `echo mem > /sys/power/state` (testado). Comandos do Kindle fora do PATH no SSH: usar `/usr/sbin/eips`.
- **`eips -g` ignora posição x/y** e o FBInk não gira texto → relógio desenhado pelo servidor em cada imagem do pacote (sem binários extras no Kindle).
- **Wi-Fi com framework parado:** qualquer `lipc-set-prop com.lab126.cmd wirelessEnable` (inclusive `1` com ela já ligada) derruba a reconexão. Sem mexer, ela volta sozinha ~11 s após acordar (5 de 5 testes) → o script só espera a rede (até 60 s, depois `ensureConnection`).
- **Alarme de acordar:** `mxc_rtc.0/wakeup_enable` (kindle-dash) perdeu o alarme no 4º ciclo e o Kindle dormiu 7,9 h. `/sys/class/rtc/rtc1/wakealarm` (pmic_rtc) acordou 8 de 8 + teste de 10 min do painel → usar rtc1.
- **Alarme curto (`< 5 s`) no `rtc1`:** (04/12) acordar 1 s antes da virada do minuto (`:59`) gerava `alarme=1 s`, que vencia durante os ~0,5–0,8 s de entrada em suspend e deixava o Kindle dormindo sem acordar (`23472 s` / 6h31m). Agora só aplica `pausa` quando desenhou e usa `sleep` (sem suspender) se `alarme < 5 s`, além de trava de `< 5 s` dentro de `dormir()`.
- **Alarme do `rtc1` não pode ser conferido:** (05/12) `cat wakealarm` lê vazio mesmo armado e `echo` nele sempre retorna 0 (até com horário no passado); `/proc/driver/rtc` é o rtc0. Trava "ler de volta e só suspender se armou" deixaria o Kindle sempre acordado → descartada.
- **Log do Kindle no PC:** (05/12) a última linha do `log.txt` vai na query do `/pacote.tar` (`&log=`, só ASCII, 200 chars; wget do busybox não faz POST) e o servidor grava em `kindle.log` sem repetir. Falhas na bateria ficam visíveis sem SSH (o Kindle só fica acordado segundos).
- **Rede "conectada" mas morta por 17 h** (06/12 17:04 → 07/12 10:37): na bateria, a cada 30 min `cm=CONNECTED` e ping ao PC falhando, com o PC ligado (até 00:57 e de novo desde 07:10); bateria 53→43%, não acabou. Script contava como "PC desligado" e nunca recuperava; voltou após reinício. Agora, na falha, pinga o roteador (rota padrão): não responde (ou sem rota) = rede do Kindle fora → conta para reassociar (2ª) e reiniciar (3ª). Log mostra `roteador=0/1` e `mv=` (tensão, para calibrar o aviso de bateria baixa, hoje por %).
- **PC não respondeu ao ping com Wi-Fi conectada** (04/12 21:41): 1 ciclo perdido + recuo de 5 min (intervalo de 11 min no servidor). Causa desconhecida; acompanhar no `kindle.log`.
- **Medidor de bateria:** `lipc-get-prop com.lab126.powerd battLevel` trava (mostrou 100% por horas; o real era bem menor). Usar `/sys/devices/system/yoshi_battery/yoshi_battery0/battery_capacity`. Bateria desta unidade já gasta: `battery_lmd` ≈ 446 mAh (nova ≈ 890).
- **Consumo medido:** suspenso a noite toda: 89% → 86% em 8 h (ótimo). Ciclo do painel: suspensão nunca falhou (14/14); acordado ~3 s nos minutos comuns e ~14 s nos minutos com download (Wi-Fi volta em ~11 s).
- **Wi-Fi presa em `cmState=PENDING`** (aconteceu após ~4 h na bateria): `ensureConnection` não resolve; reiniciar resolve → o script reinicia o Kindle após 3 falhas seguidas com a Wi-Fi fora (não reinicia se só o PC estiver desligado).
- **Wi-Fi PENDING quase diária na bateria** (02/12 21:13, 03/12 21:57): o reinício automático sempre recupera (~40 min sem atualizar). `/var/log` (messages, netlog, wpa_supplicant, udhcpc.log) é RAM e some no reinício; agora `diagnostico()` copia tudo + `wpa_cli status`/`ifconfig`/`dmesg` para `painel/diag/MMDD-HHMM` antes de reiniciar (5 últimas). Na 2ª falha tenta `wpa_cli reassociate` (interface `wlan0`): testado em 05/12 com a Wi-Fi saudável (volta em < 1 s, nem derruba o SSH); ainda não visto contra PENDING real.
- **Pacote `Update_painel_install.bin`** (05/12): `kindletool extract` no Kindle confere — assinatura dev key, Kindle 4 NT, `install.sh` + `painel.init` idênticos ao repositório e ao instalado em `/etc/init.d/painel`. Nunca rodado via "Update Your Kindle" (sem `instalacao.log`); o init atual foi posto à mão.
- **Modo noturno e avisos** (01/12): `GetLastInputInfo` mede a ociosidade do PC; ≥ `ocioso_min` sem música → pacote só com `noturno.png` e o Kindle dorme direto até a próxima checagem (30 min, ou o início do aviso de um compromisso). Avisos por notificação do Windows (AUMID do PowerShell, app sem pacote não tem o seu; precisa de `winrt-Windows.Data.Xml.Dom`): Kindle 15 min atrasado em relação ao combinado e bateria < 20%, uma vez cada.
- **Sem conexão / redesenho parcial** (01/12): o pacote traz `offline.png` ("Sem conexão com o PC desde HH:MM"), mostrada quando acaba a imagem do minuto. Do 2º quadro em diante vem também `HHMM.reg` + `HHMM.raw.gz`: só a faixa que mudou, já em bytes do framebuffer (8 bpp, 600/linha, 0 = branco, 16 tons). O Kindle escreve com `dd` em `/dev/fb0` e atualiza só a região com o `fbink` do KOReader (compilado sem suporte a imagem, `-s` + `-w` funciona; testado). Em geral é só o dígito do minuto (~75×55 px, 1 KB). Completo (`eips -f`) a cada 10 trocas e logo após cada download.
- **PC desligado à noite drenou a bateria** (teste de 30/11): cada tentativa ficava ~114 s acordada com Wi-Fi (esperas de 60+30 s e `wget` sem tempo-limite), a cada 7 min, por 6 h. Agora: Wi-Fi conectada + PC mudo desiste em 15 s, `wget` tem vigia de 30 s (busybox 1.7.2 não tem `-T`) e o intervalo entre falhas dobra (5→10→20→30 min). Na bateria (~250 mAh reais estimados) o painel durou 11,5 h mesmo com esse desperdício; medidor `battery_capacity` também não é confiável (100→17% em 1,5 h).
- **Tomada com bateria cheia:** corrente ~0 → script entende "bateria" e suspende (SSH só nas janelas de download). Inofensivo.
- **Detecção de tomada:** `isCharging` fica 0 em carregador de tomada sem linhas de dados (testado) e `battery_current` cai para `<= 20` perto de 100%; usar `/sys/devices/platform/fsl-usb2-udc/connected = 1` ou `chrgraw_voltage > 200` + `isCharging` + `battery_current > 20`.
- **Troca de página pelos botões na bateria:** o `/pacote.tar` inclui `pagina` e `p0.png`..`p6.png` (todas as 7 páginas em cache local; 4 = tempo, 5 = música, 6 = fotos). Ao acordar antecipadamente do suspend (botão liga/desliga ou tecla) ou ao apertar botão de página (`103`/`105`/`106`/`108`/`104`/`109`/`191`/`193`), o painel mantém uma janela interativa de 25 s acordada trocando `p0..p6` instantaneamente sem usar Wi-Fi; ao vencer os 25 s, sincroniza os quadros por minuto da página escolhida.
- **Rotativo / fotos rápidos só na tomada:** (13/12) `rotativo_seg` / `fotos_seg` `< 60 s` causam 120 ciclos/h de `echo mem` na bateria e drenam/travam o K4; com `carregando=0` o servidor trava `passo = 60 s` e intervalos `>= 300 s`.
- **Runlevel:** o K4 usa `/etc/rc5.d`; processo em segundo plano com `&` num script de init morre ao fim do boot → usar `start-stop-daemon -b`. `reboot` fora do PATH no SSH: `/sbin/reboot`.
- **Processos no Kindle:** `&` morre ao fechar o SSH e não há `nohup`/`setsid`; usar `/sbin/start-stop-daemon -S -b`. O `ps` do Kindle não mostra argumentos — contar via `/proc/*/cmdline`. Trava `/tmp/painel.lock` impede instância dupla.
- **Kindle some da varredura de rede** quando a Wi-Fi está em economia de energia (não responde ARP/ping) — não confiar em ping para achar o IP; usar IP fixo.
- **Relógio deriva** no suspend → sincronizar NTP a cada checagem Wi-Fi.
- **Wi-Fi**: roteador precisa ter rede 2.4 GHz WPA2.
- **Privacidade**: notificações trafegam em HTTP na LAN. Manter servidor só na rede local; token simples no `POST /event`.
- **Acesso às notificações revogado** no Windows: API devolve lista vazia sem erro → servidor avisa no console na partida; reativar em Configurações > Privacidade > Notificações.
- **Notificações só enquanto o PC está logado**: o coletor roda na sessão do usuário (Agendador de Tarefas "ao fazer logon", não "ao iniciar").
- **Brick**: jailbreak do K4 é reversível e bem documentado; não gravar nada em `/` além do necessário.

## 9. Perguntas em aberto

1. ~~Onde roda o servidor?~~ → **PC Windows sempre ligado** (2026-11-29).
2. Já usa Home Assistant? Se sim, parte do trabalho já existe (sibbl).
3. ~~Kindle na tomada?~~ → **bateria**, modo tomada automático quando carregar.
4. ~~Temperatura?~~ → **cidade (Open-Meteo)**, sensor opcional via `POST /event`.
5. ~~Firmware?~~ → **4.1.4**.
6. ~~Cidade?~~ → **Fortaleza-CE**, clima a cada 30 min.
7. ~~Intervalo?~~ → **adaptativo 30 ↔ 5 min** (§5.1).
8. ~~Tarefas?~~ → **Google Agenda** (endereço secreto iCal).

Todas as perguntas respondidas. Próximo passo: Fase 0 (jailbreak, no Kindle) e Fase 1 (servidor, no PC) podem andar em paralelo.
