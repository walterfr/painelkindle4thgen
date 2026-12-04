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

log() { echo "$(date -u '+%d %H:%M:%S') $*" >> "$LOG"; }
# isCharging fica 0 em carregador de tomada sem dados (testado); corrente positiva = energia entrando
carregando() {
    [ "$(lipc-get-prop com.lab126.powerd isCharging)" = 1 ] && { echo 1; return; }
    [ "$(cat $BAT 2>/dev/null)" -gt 20 ] 2>/dev/null && echo 1 || echo 0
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
baixar_tar() {
    rm -f /tmp/p.tar
    wget -q -O /tmp/p.tar "$1" & wp=$!
    ( sleep 30; kill $wp ) 2>/dev/null & kp=$!
    wait $wp; r=$?
    kill $kp 2>/dev/null
    [ $r = 0 ] && [ -s /tmp/p.tar ]
}
conectada() { [ "$(lipc-get-prop com.lab126.wifid cmState)" = CONNECTED ]; }
espera_wifi() {  # até $1 segundos pela Wi-Fi associada
    t0=$(date +%s)
    until conectada; do
        [ $(( $(date +%s) - t0 )) -ge "$1" ] && return 1
        sleep 1
    done
}

baixar() {
    ultimo_dl=$(date +%s)
    # Wi-Fi conectada e PC mudo = PC desligado: desiste em 15 s (antes ficava 90 s acordado)
    alcancou=0
    if espera_wifi 60 || { lipc-set-prop com.lab126.cmd ensureConnection wifi; espera_wifi 30; }; then
        rede 15 && alcancou=1
    fi
    espera_rede=$(( $(date +%s) - ultimo_dl ))
    bat=$(sed 's/%//' $CAP)          # medidor real; o battLevel do lipc trava
    car=$(carregando)
    if [ $alcancou = 1 ] && baixar_tar "$SERVIDOR/pacote.tar?t=$TOKEN&bateria=$bat&carregando=$car"; then
        rm -f "$PAC"/*
        tar -xf /tmp/p.tar -C "$PAC"
        rm -f /tmp/p.tar
        read seg quando < "$PAC/info"
        date -u "$quando" >/dev/null     # acerta o relógio pelo PC
        proxima=$(( $(date +%s) + seg ))
        falhas_rede=0; recuo=300
        ultimo_min=0                     # pacote novo: próximo desenho é inteiro, não recorte
        stats
        log "ok real=$(cat $CAP) carregando=$car proxima_em=${seg}s rede_em=${espera_rede}s $STATS"
    else
        # recuo dobra a cada falha (5, 10, 20, 30 min): PC desligado à noite não drena a bateria
        proxima=$(( $(date +%s) + recuo ))
        rm -f "$PAC/noturno.png"     # sem PC: troca para "Sem conexão" quando os quadros acabarem
        recuo=$((recuo * 2)); [ $recuo -gt 1800 ] && recuo=1800
        cm=$(lipc-get-prop com.lab126.wifid cmState)
        # só conta se a Wi-Fi do Kindle está fora; PC desligado (cm=CONNECTED) não reinicia nada
        [ "$cm" != CONNECTED ] && falhas_rede=$((falhas_rede + 1))
        stats
        log "falha $falhas_rede (rede_em=${espera_rede}s, cm=$cm) real=$(cat $CAP) $STATS"
        # Wi-Fi presa em PENDING não volta com ensureConnection (testado). Na 2ª falha tenta
        # reassociar (mais leve, ainda não visto funcionar); na 3ª reinicia, e o init sobe o painel.
        if [ $falhas_rede -eq 2 ]; then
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
    STATS="acordado=${acordado}s sonos=$sonos falhou_suspender=$falhas_susp"
    acordado=0; sonos=0; falhas_susp=0
}

dormir() {  # suspende até o alarme do rtc1, $1 segundos (< 5 s não suspende: suspend leva ~1 s e o alarme venceria antes)
    [ "$1" -lt 5 ] && { sleep "$1"; return; }
    echo 0 > $RTC/wakealarm
    echo $(( $(cat $RTC/since_epoch) + $1 )) > $RTC/wakealarm
    t0=$(date +%s)
    acordado=$((acordado + t0 - acordou))
    echo mem > /sys/power/state
    acordou=$(date +%s)
    sonos=$((sonos + 1))
    [ $((acordou - t0)) -lt $(( $1 / 2 )) ] && falhas_susp=$((falhas_susp + 1))
}

mkdir /tmp/painel.lock 2>/dev/null || { echo "ja rodando (apague /tmp/painel.lock se não)"; exit 1; }
mkdir -p "$PAC"
[ -f "$LOG" ] && tail -n 300 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"   # limita o tamanho
log "inicio"
/etc/init.d/framework stop >/dev/null 2>&1
lipc-set-prop com.lab126.powerd preventScreenSaver 1
proxima=0; ultimo_dl=0; trocas=99; ultimo=""; ultimo_min=0; car_antes=$(carregando)
falhas_rede=0; recuo=300; acordado=0; sonos=0; falhas_susp=0; acordou=$(date +%s)

while [ ! -f /tmp/PARAR ] && [ ! -f "$DIR/PARAR" ] && [ ! -f "$DIR/DESLIGADO" ]; do
    car=$(carregando)
    [ "$car" = 1 ] && [ "$car_antes" != 1 ] && proxima=0   # ligou na tomada: atualiza já
    car_antes=$car
    agora=$(date +%s)
    # mínimo de 30 s entre downloads (isCharging oscila na tomada e zerava o prazo)
    [ "$agora" -ge "$proxima" ] && [ $((agora - ultimo_dl)) -ge 30 ] && baixar

    hhmm=$(date -u +%H%M); min=$(( $(date +%s) / 60 ))
    if [ -f "$PAC/noturno.png" ]; then img="$PAC/noturno.png"   # PC ocioso: tela parada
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
            trocas=$((trocas + 1)); pausa=1
        else $EIPS -g "$img"; trocas=$((trocas + 1)); fi
        ultimo=$img; ultimo_min=$min
    fi

    espera=$(( 60 - $(date +%s) % 60 ))
    case "$img" in */noturno.png|*/offline.png)   # sem relógio por minuto: dorme até a próxima checagem
        espera=$(( proxima - $(date +%s) )); [ $espera -lt 5 ] && espera=5 ;;
    esac
    if [ -n "$DEBUG" ] || { [ -z "$BATERIA" ] && [ "$(carregando)" = 1 ]; }; then
        sleep $espera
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

rm -f /tmp/PARAR "$DIR/PARAR"
rmdir /tmp/painel.lock
log "fim"
/etc/init.d/framework start >/dev/null 2>&1 &
