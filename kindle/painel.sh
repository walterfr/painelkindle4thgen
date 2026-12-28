#!/bin/sh
# Painel Kindle 4. Acorda a cada minuto e mostra a imagem daquele minuto (já com a hora).
# Quando vence o prazo dado pelo servidor, espera a Wi-Fi e baixa um pacote novo de imagens.
# Na tomada não suspende (SSH sempre acessível). Parar: touch /tmp/PARAR (ou /mnt/us/painel/PARAR).
# Desligar de vez (inclusive no boot): criar /mnt/us/painel/DESLIGADO.
# Testes: DEBUG=1 nunca suspende; BATERIA=1 suspende mesmo na tomada.
# Iniciar destacado do SSH (Kindle não tem nohup; "&" morre ao fechar a sessão):
#   /sbin/start-stop-daemon -S -b -x /bin/sh -- /mnt/us/painel/painel.sh
trap '' HUP                              # sobrevive ao fim da sessão SSH que o iniciou
DIR=/mnt/us/painel
. "$DIR/config.sh"                      # SERVIDOR=http://IP:8080  TOKEN=...
PAC=/tmp/painel                          # imagens em RAM: /mnt/us some se o cabo USB virar pendrive
LOG=$DIR/log.txt                         # sobrevive a reinício
# Alarme pelo rtc1 (pmic_rtc, wakealarm padrão): o mxc_rtc/wakeup_enable do kindle-dash
# perdeu o alarme no 4º ciclo; o rtc1 acordou 8 de 8 (testado).
RTC=/sys/class/rtc/rtc1
EIPS=/usr/sbin/eips
FBINK=/mnt/us/koreader/fbink             # do KOReader (sem suporte a imagem): só atualiza região
IP=$(echo "$SERVIDOR" | sed 's#^http://##; s#[:/].*##')
BAT=/sys/devices/system/yoshi_battery/yoshi_battery0/battery_current
CAP=/sys/devices/system/yoshi_battery/yoshi_battery0/battery_capacity  # real; o battLevel do lipc trava em 100
MV=/sys/devices/system/yoshi_battery/yoshi_battery0/battery_voltage   # mV, para calibrar o aviso de bateria
USB=/sys/devices/platform/fsl-usb2-udc/connected
VBUS=/sys/devices/platform/fsl-usb2-udc/chrgraw_voltage

BREG=/sys/devices/system/yoshi_battery/yoshi_battery0/battreg           # endereço (hex) do registrador do medidor
# O kernel só relê o medidor após ~20 s seguidos acordado; nos ciclos curtos $CAP e $MV ficavam presos
# (23/12: 29% por 9 h, depois 10%). Lê direto no chip (bq27x10): 2c = carga %, 08/09 = tensão em mV.
reg() { echo "$1" > $BREG && awk '/Value:/ {print $2}' ${BREG}_value; } 2>/dev/null
bateria() {  # duas leituras iguais de 1 a 100; senão (falha de I2C, 0%) vale a do kernel
    b1=$(reg 2c); b2=$(reg 2c)
    case "$b1" in 0x?|0x??) [ "$b1" = "$b2" ] && [ $((b1)) -ge 1 ] && [ $((b1)) -le 100 ] && { echo $((b1)); return; } ;; esac
    sed 's/%//' $CAP
}
tensao() {
    v1=$(reg 9); v0=$(reg 8); v2=$(reg 9)   # byte alto duas vezes: não mistura duas medições
    case "$v1$v0" in 0x*0x*) [ "$v1" = "$v2" ] && [ $((v1)) -gt 0 ] && { echo $((v1 * 256 + v0)); return; } ;; esac
    cat $MV 2>/dev/null
}

log() { echo "$(date -u '+%d %H:%M:%S') $*" >> "$LOG"; }
# isCharging fica 0 em carregador de tomada sem dados (testado); connected=1 ou chrgraw_voltage>200 detecta cabo a 100%
cabo() {
    [ "$(cat $USB 2>/dev/null)" = 1 ] && { echo 1; return; }
    [ "$(cat $VBUS 2>/dev/null)" -gt 200 ] 2>/dev/null && { echo 1; return; }
    [ "$(lipc-get-prop com.lab126.powerd isCharging)" = 1 ] && { echo 1; return; }
    [ "$(cat $BAT 2>/dev/null)" -gt 20 ] 2>/dev/null && echo 1 || echo 0
}
# O sinal do cabo pode mentir (28/12: 100% -> 79% em 77 min "carregando", acordado o tempo todo). Caiu 5 pontos
# do pico = está na bateria, até subir 2 ou o sinal sair. Na tomada é normal oscilar de 100 a 96.
PICO=/tmp/painel.pico   # "referência falso": pico da carga ou, com falso=1, o ponto mais baixo desde então
carregando() {
    [ "$(cabo)" = 1 ] || { rm -f $PICO; echo 0; return; }
    cg=$(bateria)
    case "$cg" in ''|*[!0-9]*) echo 1; return ;; esac
    ref=""; falso=0
    [ -f $PICO ] && read ref falso < $PICO
    case "$ref" in ''|*[!0-9]*) ref=$cg; falso=0 ;; esac
    if [ "$falso" = 1 ]; then
        [ $cg -lt $ref ] && ref=$cg
        [ $cg -ge $((ref + 2)) ] && { ref=$cg; falso=0; log "carga subindo: na tomada de novo"; }
    else
        [ $cg -gt $ref ] && ref=$cg
        [ $((ref - cg)) -ge 5 ] && { log "aviso: carga caiu de ${ref}% para ${cg}% com sinal de tomada; modo bateria"; ref=$cg; falso=1; }
    fi
    echo "$ref $falso" > $PICO
    [ "$falso" = 1 ] && echo 0 || echo 1
}
# Espera a rede até $1 segundos. Não mexer na Wi-Fi: ela volta sozinha ~11 s após acordar
# (testado); "wirelessEnable" com o framework parado derruba a reconexão.
rede() {
    t0=$(date +%s)
    until ping -c 1 "$IP" >/dev/null 2>&1; do
        [ $(( $(date +%s) - t0 )) -ge "$1" ] && return 1
        sleep 1
    done
}

# wget do busybox 1.7.2 não tem -T: servidor fora do ar o prendia ~80 s (testado). Vigia de 30 s.
baixar_arq() {
    rm -f "$2"
    wget -q -O "$2" "$1" & wp=$!
    ( sleep 30; kill $wp ) 2>/dev/null & kp=$!
    wait $wp; r=$?
    kill $kp 2>/dev/null
    [ $r = 0 ] && [ -s "$2" ]
}
baixar_tar() { baixar_arq "$1" /tmp/p.tar; }
conectada() { [ "$(lipc-get-prop com.lab126.wifid cmState)" = CONNECTED ]; }
espera_wifi() {  # até $1 segundos pela Wi-Fi associada
    t0=$(date +%s)
    until conectada; do
        [ $(( $(date +%s) - t0 )) -ge "$1" ] && return 1
        sleep 1
    done
}

escolher_servidor() {
    alcancou=0
    espera_wifi 60 || { lipc-set-prop com.lab126.cmd ensureConnection wifi; espera_wifi 30; } || return 1
    rede 15 && { alcancou=1; return 0; }
    [ -z "$SERVIDORES" ] && return 1
    for cand in $SERVIDORES; do
        [ "$cand" = "$SERVIDOR" ] && continue
        h=$(echo "$cand" | sed 's#^http://##; s#[:/].*##')
        [ -z "$h" ] && continue
        if ping -c 1 "$h" >/dev/null 2>&1 || { sleep 2; ping -c 1 "$h" >/dev/null 2>&1; }; then
            SERVIDOR="$cand"
            IP="$h"
            alcancou=1
            log "servidor: trocado para $SERVIDOR"
            return 0
        fi
    done
    return 1
}

ler_pagina() {
    pag=$(cat /tmp/painel.pagina 2>/dev/null)
    [ -z "$pag" ] && pag=$(cat "$PAC/pagina" 2>/dev/null)
    case "$pag" in 0|1|2|3|4|5|6|7|8|9) ;; *) pag=0 ;; esac
}

baixar() {
    ultimo_dl=$(date +%s)
    # wget do busybox não faz POST: última linha do log (falha/ok do ciclo anterior) vai na query.
    # Só ASCII imprimível, 200 chars, sed no lugar de urlencode (% primeiro).
    log_q=$(tail -n 1 "$LOG" 2>/dev/null | tr -cd ' -~' | cut -c1-200 |         sed 's/%/%25/g; s/ /%20/g; s/&/%26/g; s/=/%3D/g; s/#/%23/g; s/+/%2B/g')
    # Wi-Fi conectada e PC mudo = PC desligado: desiste em 15 s (antes ficava 90 s acordado)
    escolher_servidor
    pulso                            # rede lenta não é trava
    espera_rede=$(( $(date +%s) - ultimo_dl ))
    bat=$(bateria)                   # medidor real; o battLevel do lipc trava
    car=$(carregando)
    pag_q=""
    if [ -f /tmp/painel.pagina ]; then
        ler_pagina
        pag_q="&pagina=$pag"
    fi
    est_q=""
    if [ -f "$PAC/noturno.png" ]; then
        est_md5=$(cat "$PAC/estado.md5" 2>/dev/null | tr -cd '0-9a-f')
        [ -n "$est_md5" ] && est_q="&estado_md5=$est_md5"
    fi
    if [ $alcancou = 1 ] && baixar_tar "$SERVIDOR/pacote.tar?t=$TOKEN&bateria=$bat&carregando=$car$pag_q$est_q&log=$log_q"; then
        tela_md5=""                      # quadro do minuto na tela (antes de apagar o pacote velho)
        case "$ultimo" in "$PAC"/[0-9]*.png) tela_md5=$(md5sum "$ultimo" 2>/dev/null | awk '{print $1}') ;; esac
        rm -rf /tmp/p_new
        mkdir -p /tmp/p_new
        if ! tar -xf /tmp/p.tar -C /tmp/p_new 2>/dev/null || [ ! -s /tmp/p_new/info ]; then
            rm -f /tmp/p.tar
            rm -rf /tmp/p_new
            log "falha: pacote tar invalido ou vazio"
            proxima=$(( $(date +%s) + recuo ))
            recuo=$((recuo * 2)); [ $recuo -gt 1800 ] && recuo=1800
            return 1
        fi
        rm -f /tmp/p.tar
        if [ -f /tmp/p_new/manter ] && [ -f "$PAC/noturno.png" ]; then
            cp /tmp/p_new/info "$PAC/info"
            rm -rf /tmp/p_new
            read seg quando < "$PAC/info"
            date -u "$quando" >/dev/null
            proxima=$(( $(date +%s) + seg ))
            falhas_rede=0; recuo=300
            stats
            log "ok (mantido) real=${bat}% carregando=$car proxima_em=${seg}s rede_em=${espera_rede}s $STATS"
            return 0
        fi
        rm -f "$PAC"/*
        mv /tmp/p_new/* "$PAC/"
        rm -rf /tmp/p_new
        [ -f "$PAC/limpar_pagina" ] && rm -f /tmp/painel.pagina
        if [ -s "$PAC/ota.md5" ]; then
            nova_md5=$(tr -d ' \r\n' < "$PAC/ota.md5")
            atual_md5=$(md5sum "$DIR/painel.sh" | awk '{print $1}')
            tentou=$(cat /tmp/ota.tentou 2>/dev/null)
            if [ -n "$nova_md5" ] && [ "$nova_md5" != "$atual_md5" ] && [ "$nova_md5" != "$tentou" ]; then
                echo "$nova_md5" > /tmp/ota.tentou
                if baixar_arq "$SERVIDOR/painel.sh?t=$TOKEN" /tmp/painel.sh.new; then
                    dl_md5=$(md5sum /tmp/painel.sh.new | awk '{print $1}')
                    if [ "$dl_md5" = "$nova_md5" ] && sh -n /tmp/painel.sh.new 2>/dev/null && ! tr -cd '\r' < /tmp/painel.sh.new | grep -q .; then
                        if mv /tmp/painel.sh.new "$DIR/painel.sh"; then
                            parar_botoes
                            parar_vigia
                            chmod +x "$DIR/painel.sh"
                            log "ota: atualizado para $nova_md5"
                            sync
                            rmdir /tmp/painel.lock 2>/dev/null
                            exec /bin/sh "$DIR/painel.sh"
                        fi
                    else
                        rm -f /tmp/painel.sh.new
                        log "ota: rejeitado (md5=$dl_md5 esperado=$nova_md5)"
                    fi
                else
                    rm -f /tmp/painel.sh.new
                    log "ota: falha ao baixar painel.sh"
                fi
            fi
        fi
        read seg quando < "$PAC/info"
        date -u "$quando" >/dev/null     # acerta o relógio pelo PC
        pag_pac=$(cat "$PAC/pagina" 2>/dev/null)
        case "$pag_pac" in 0|1|2|3|4|5|6|7|8|9) ;; *) pag_pac=0 ;; esac
        pag_pendente=0
        proxima=$(( $(date +%s) + seg ))
        falhas_rede=0; recuo=300
        ultimo=""
        # pacote novo: inteiro, a não ser que a tela seja o "minuto anterior" dele (só a hora mudou)
        [ -n "$tela_md5" ] && [ "$tela_md5" = "$(cat "$PAC/ant.md5" 2>/dev/null)" ] || ultimo_min=0
        stats
        log "ok real=${bat}% carregando=$car proxima_em=${seg}s rede_em=${espera_rede}s $STATS"
    else
        # recuo dobra a cada falha (5, 10, 20, 30 min): PC desligado à noite não drena a bateria
        proxima=$(( $(date +%s) + recuo ))
        rm -f "$PAC/noturno.png" "$PAC/estado.md5"     # sem PC: troca para "Sem conexão" e não aceita "manter" velho
        recuo=$((recuo * 2)); [ $recuo -gt 1800 ] && recuo=1800
        cm=$(lipc-get-prop com.lab126.wifid cmState)
        # só conta se a rede do Kindle está fora; PC desligado não reinicia nada. cm=CONNECTED não
        # basta: 06/12 ficou 17 h "conectada" sem alcançar o PC ligado. O roteador responder = PC fora.
        gw=$(route -n | awk '$1 == "0.0.0.0" {print $2; exit}')
        if [ "$cm" = CONNECTED ] && [ -n "$gw" ] && ping -c 1 "$gw" >/dev/null 2>&1; then gw_ok=1; else gw_ok=0; fi
        [ $gw_ok = 0 ] && falhas_rede=$((falhas_rede + 1))
        stats
        log "falha $falhas_rede (rede_em=${espera_rede}s, cm=$cm, roteador=$gw_ok) real=${bat}% $STATS"
        # Wi-Fi presa em PENDING não volta com ensureConnection (testado). Na 2ª falha tenta
        # reassociar (07/12: recuperou 2 vezes); na 3ª reinicia, e o init sobe o painel.
        if [ $gw_ok = 0 ] && [ $falhas_rede -eq 2 ]; then   # só quando esta falha foi de rede
            log "reassociando a Wi-Fi: $(wpa_cli reassociate 2>&1 | tail -n 1)"
        elif [ $falhas_rede -ge 3 ]; then
            diagnostico
            log "3 falhas seguidas: reiniciando o Kindle"
            sync; /sbin/reboot
        fi
    fi
}

# /var/log fica em RAM e some no reinício: guarda os logs da Wi-Fi para achar a causa da trava.
# Uma pasta por ocorrência em painel/diag (pendrive do Kindle), só as 5 últimas.
diagnostico() {
    d=$DIR/diag/$(date -u +%m%d-%H%M)
    mkdir -p "$d"
    for f in messages netlog wpa_supplicant udhcpc.log; do tail -n 400 /var/log/$f > "$d/$f" 2>/dev/null; done
    { echo "cmState=$(lipc-get-prop com.lab126.wifid cmState)"; wpa_cli status; ifconfig -a; dmesg | tail -n 80; } \
        > "$d/estado.txt" 2>&1
    ls -dt $DIR/diag/* | sed 1,5d | while read velho; do rm -rf "$velho"; done
}

# Estatística desde o último download: tempo acordado, sonos e suspensões que falharam.
# (em variável, não "$(stats)": subshell não zeraria os contadores)
stats() {
    STATS="acordado=${acordado}s sonos=$sonos falhou_suspender=$falhas_susp recortes=$recortes inteiros=$inteiros mv=$(tensao)"
    acordado=0; sonos=0; falhas_susp=0; recortes=0; inteiros=0
}

dormir() {  # suspende até o alarme do rtc1, $1 segundos (< 5 s não suspende: suspend leva ~1 s e o alarme venceria antes)
    [ "$1" -lt 5 ] && { sleep "$1"; return; }
    echo 0 > $RTC/wakealarm
    echo $(( $(cat $RTC/since_epoch) + $1 )) > $RTC/wakealarm
    # não dá para conferir o alarme: no rtc1 o wakealarm lê vazio mesmo armado e o echo sempre retorna 0 (testado)
    t0=$(date +%s)
    acordado=$((acordado + t0 - acordou))
    echo mem > /sys/power/state
    acordou=$(date +%s)
    sonos=$((sonos + 1))
    dur=$((acordou - t0))
    if [ "$1" -ge 10 ] && [ "$dur" -lt $(( $1 - 3 )) ] && [ "$dur" -ge 2 ]; then
        # acordou antes do alarme (liga/desliga ou tecla): 25 s para os botões + redesenho completo (pisca)
        # para mostrar que está acordado; sem isso a tela não mudava e parecia que o botão não funcionou
        echo $((acordou + 25)) > /tmp/painel.ativo
        ultimo=""; trocas=99
    fi
    [ "$dur" -lt 3 ] && falhas_susp=$((falhas_susp + 1))
}

# Vigia: em 20/12 o painel travou acordado (kernel vivo, sem "ok" nem "falha" no log) e a bateria zerou.
# 5 min acordado (sleep não conta a suspensão) sem o laço principal dar sinal: guarda o estado e reinicia.
pulso() { batida=$((batida + 1)); echo "$batida" > /tmp/painel.vivo; }

dormindo_na_tomada() {  # espera longa de propósito (até 30 min). O sleep do ash aparece como painel.sh; zumbi tem cmdline vazio
    read vsp < /tmp/painel.sleep && grep -q painel "/proc/$vsp/cmdline"
} 2>/dev/null

socorro() {  # sem lipc/wpa_cli antes de salvar: podem ser justamente o que travou
    d=$DIR/diag/$(date -u +%m%d-%H%M)-vigia
    mkdir -p "$d"
    for p in /proc/[0-9]*; do   # estado (D = preso no kernel), onde está parado e comando
        echo "${p#/proc/} pai=$(awk '/^PPid/ {print $2}' $p/status) $(awk '/^State/ {print $2}' $p/status) $(cat $p/wchan) $(tr '\0' ' ' < $p/cmdline)"
    done > "$d/processos.txt" 2>/dev/null
    dmesg | tail -n 120 > "$d/dmesg.txt"
    for f in messages netlog wpa_supplicant; do tail -n 400 /var/log/$f > "$d/$f" 2>/dev/null; done
    tail -n 20 /tmp/painel.keys.log > "$d/teclas.txt" 2>/dev/null
    ls -dt $DIR/diag/* | sed 1,5d | while read velho; do rm -rf "$velho"; done
    log "vigia: painel travado, reiniciando o Kindle"
}

iniciar_vigia() {
    (
        antes=""; parado=0
        while [ ! -f /tmp/PARAR ] && [ ! -f "$DIR/PARAR" ] && [ ! -f "$DIR/DESLIGADO" ]; do
            sleep 30
            vivo=$(cat /tmp/painel.vivo 2>/dev/null)
            if [ "$vivo" != "$antes" ] || dormindo_na_tomada; then antes=$vivo; parado=0; continue; fi
            parado=$((parado + 1))
            [ $parado -lt 10 ] && continue
            ( sleep 90; /sbin/reboot -n -f ) &   # se salvar ou o reboot também travar
            socorro
            sync; /sbin/reboot
            sleep 120
        done
    ) &
    vigia_pid=$!
}
parar_vigia() { [ -n "$vigia_pid" ] && kill -9 "$vigia_pid" 2>/dev/null; }

iniciar_botoes() {
    WFK=""
    for b in /usr/sbin/waitforkey /usr/bin/waitforkey; do [ -x "$b" ] && WFK="$b" && break; done
    [ -z "$WFK" ] && return
    (
        trap 'kill $wfk_pid 2>/dev/null; exit 0' TERM INT
        while [ ! -f /tmp/PARAR ] && [ ! -f "$DIR/PARAR" ] && [ ! -f "$DIR/DESLIGADO" ]; do
            $WFK > /tmp/painel.key 2>/dev/null &
            wfk_pid=$!
            echo "$wfk_pid" > /tmp/painel.wfk
            wait $wfk_pid 2>/dev/null || { sleep 1; continue; }
            code=""; state=""
            read code state < /tmp/painel.key 2>/dev/null
            [ -z "$code" ] && continue
            echo "$(date -u +%H%M%S) code=$code state=$state" >> /tmp/painel.keys.log
            [ -n "$state" ] && [ "$state" != 1 ] && continue
            ler_pagina
            mudou=0
            case "$code" in
                104|191|106|108) pag=$(( (pag + 1) % 10 )); echo "$pag" > /tmp/painel.pagina; : > /tmp/painel.trocar; mudou=1 ;;
                193|109|105|103) pag=$(( (pag + 9) % 10 )); echo "$pag" > /tmp/painel.pagina; : > /tmp/painel.trocar; mudou=1 ;;
                102) rm -f /tmp/painel.pagina; : > /tmp/painel.agora; mudou=1 ;;
                194) : > /tmp/painel.agora; mudou=1 ;;
            esac
            if [ "$mudou" = 1 ]; then
                echo $(( $(date +%s) + 25 )) > /tmp/painel.ativo
                if [ -s /tmp/painel.sleep ]; then
                    read spid < /tmp/painel.sleep 2>/dev/null
                    [ -n "$spid" ] && kill "$spid" 2>/dev/null
                fi
            fi
        done
    ) &
    btn_pid=$!
}

parar_botoes() {
    [ -n "$btn_pid" ] && kill -9 "$btn_pid" 2>/dev/null
    if [ -s /tmp/painel.wfk ]; then
        read wp < /tmp/painel.wfk 2>/dev/null
        [ -n "$wp" ] && kill -9 "$wp" 2>/dev/null
        rm -f /tmp/painel.wfk
    fi
}

mkdir /tmp/painel.lock 2>/dev/null || { echo "ja rodando (apague /tmp/painel.lock se não)"; exit 1; }
mkdir -p "$PAC"
[ -f "$LOG" ] && tail -n 300 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"   # limita o tamanho
motivo=""
tail -n 1 "$LOG" 2>/dev/null | grep -q "vigia:" && motivo=" (o vigia reiniciou o Kindle travado)"
log "inicio$motivo"
/etc/init.d/framework stop >/dev/null 2>&1
lipc-set-prop com.lab126.powerd preventScreenSaver 1
killall -9 waitforkey 2>/dev/null
for w in /sys/devices/platform/tequila-keypad/power/wakeup /sys/devices/platform/fiveway/power/wakeup; do
    [ -w "$w" ] && echo enabled > "$w" 2>/dev/null
done
btn_pid=""
iniciar_botoes
batida=0; vigia_pid=""
pulso
iniciar_vigia
proxima=0; ultimo_dl=0; trocas=99; ultimo=""; ultimo_min=0; car_antes=$(carregando)
pag_pac=0; pag_pendente=0
falhas_rede=0; recuo=300; acordado=0; sonos=0; falhas_susp=0; recortes=0; inteiros=0; acordou=$(date +%s)

while [ ! -f /tmp/PARAR ] && [ ! -f "$DIR/PARAR" ] && [ ! -f "$DIR/DESLIGADO" ]; do
    pulso
    car=$(carregando)
    [ "$car" = 1 ] && [ "$car_antes" != 1 ] && proxima=0   # ligou na tomada: atualiza já
    car_antes=$car
    agora=$(date +%s)
    forcar=0
    if [ -f /tmp/painel.trocar ]; then
        rm -f /tmp/painel.trocar
        ler_pagina
        if [ -f "$PAC/p$pag.png" ]; then
            $EIPS -g "$PAC/p$pag.png"
            ultimo="$PAC/p$pag.png"; ultimo_min=0; trocas=$((trocas + 1)); pag_pendente=1
        else
            proxima=0; forcar=1
        fi
    fi
    ativo_ate=$(cat /tmp/painel.ativo 2>/dev/null)
    case "$ativo_ate" in ''|*[!0-9]*) ativo_ate=0 ;; esac
    if [ "$pag_pendente" = 1 ] && [ "$agora" -ge "$ativo_ate" ]; then
        pag_pendente=0
        ler_pagina
        if [ "$pag" != "$pag_pac" ]; then
            proxima=0; forcar=1
        else
            ultimo=""
        fi
    fi
    [ -f /tmp/painel.agora ] && { rm -f /tmp/painel.agora; proxima=0; forcar=1; }
    # mínimo de 30 s entre downloads (isCharging oscila na tomada e zerava o prazo)
    [ "$agora" -ge "$proxima" ] && { [ "$forcar" = 1 ] || [ $((agora - ultimo_dl)) -ge 30 ]; } && baixar

    # quadro do instante: um por minuto (HHMM) ou, no rotativo rápido, um a cada $passo s (HHMMSS), em UTC
    passo=$(cat "$PAC/passo" 2>/dev/null)
    case "$passo" in ''|*[!0-9]*) passo=60 ;; esac
    [ "$passo" -lt 10 ] && passo=60
    t=$(date +%s); min=$((t / passo)); s=$((t - t % passo)); s=$((s % 86400))
    if [ "$passo" = 60 ]; then hhmm=$(printf '%02d%02d' $((s / 3600)) $((s % 3600 / 60)))
    else hhmm=$(printf '%02d%02d%02d' $((s / 3600)) $((s % 3600 / 60)) $((s % 60))); fi
    if [ "$pag_pendente" = 1 ] && [ -f "$PAC/p$pag.png" ]; then
        img="$PAC/p$pag.png"
    elif [ -f "$PAC/noturno.png" ]; then
        img="$PAC/noturno.png"   # PC ocioso: tela parada
    else
        img="$PAC/$hhmm.png"
        [ -f "$img" ] || img="$PAC/offline.png"   # pacote acabou (PC fora): "Sem conexão desde..."
    fi
    pausa=0
    if [ -f "$img" ] && [ "$img" != "$ultimo" ]; then
        pausa=2                               # deixa o e-ink terminar de desenhar
        if [ $trocas -ge 10 ]; then $EIPS -f -g "$img"; trocas=0   # completo: tira fantasma
        elif [ -x "$FBINK" ] && [ -f "$PAC/$hhmm.reg" ] && [ "$min" = $((ultimo_min + 1)) ]; then
            # só o que mudou desde o quadro do minuto anterior (em geral o dígito do minuto)
            read topo esq larg alt < "$PAC/$hhmm.reg"
            zcat "$PAC/$hhmm.raw.gz" | dd of=/dev/fb0 bs=600 seek=$topo 2>/dev/null
            $FBINK -q -s top=$topo,left=$esq,width=$larg,height=$alt -w
            trocas=$((trocas + 1)); pausa=1; recortes=$((recortes + 1))
        else $EIPS -g "$img"; trocas=$((trocas + 1)); inteiros=$((inteiros + 1)); fi
        ultimo=$img; ultimo_min=$min
    fi

    espera=$(( passo - $(date +%s) % passo ))
    case "$img" in */noturno.png|*/offline.png)   # sem relógio por minuto: dorme até a próxima checagem
        espera=$(( proxima - $(date +%s) )); [ $espera -lt 5 ] && espera=5 ;;
    esac
    { [ -f /tmp/painel.agora ] || [ -f /tmp/painel.trocar ]; } && continue
    agora=$(date +%s)
    ativo_ate=$(cat /tmp/painel.ativo 2>/dev/null)
    case "$ativo_ate" in ''|*[!0-9]*) ativo_ate=0 ;; esac
    if [ -n "$DEBUG" ] || { [ -z "$BATERIA" ] && [ "$car" = 1 ]; } || [ "$agora" -lt "$ativo_ate" ]; then
        s_wait=$espera
        if [ "$car" != 1 ] && [ "$ativo_ate" -gt "$agora" ]; then
            rem=$((ativo_ate - agora))
            [ "$rem" -lt "$s_wait" ] && s_wait=$rem
            [ "$s_wait" -lt 1 ] && s_wait=1
        fi
        sleep $s_wait & echo $! > /tmp/painel.sleep; wait $! 2>/dev/null; rm -f /tmp/painel.sleep
    else
        alarme=$((espera - pausa))
        if [ $alarme -lt 5 ]; then
            sleep $espera
        else
            [ $pausa -gt 0 ] && sleep $pausa
            dormir $alarme
        fi
    fi
done

parar_botoes
parar_vigia
rm -f /tmp/PARAR "$DIR/PARAR" /tmp/painel.agora /tmp/painel.trocar /tmp/painel.ativo /tmp/painel.sleep /tmp/painel.key /tmp/painel.keys.log /tmp/painel.wfk /tmp/painel.vivo
rmdir /tmp/painel.lock
log "fim"
/etc/init.d/framework start >/dev/null 2>&1 &
