#!/bin/sh
# Painel Kindle 4. Acorda a cada minuto e mostra a imagem daquele minuto (já com a hora).
# Quando vence o prazo dado pelo servidor, espera a Wi-Fi e baixa um pacote novo de imagens.
# Na tomada não suspende (SSH sempre acessível). Parar: touch /tmp/PARAR (ou /mnt/us/painel/PARAR).
# Desligar de vez (inclusive no boot): criar /mnt/us/painel/DESLIGADO.
# Teste sem suspender: DEBUG=1 sh painel.sh
# Iniciar destacado do SSH (Kindle não tem nohup; "&" morre ao fechar a sessão):
#   /sbin/start-stop-daemon -S -b -x /bin/sh -- /mnt/us/painel/painel.sh
trap '' HUP                              # sobrevive ao fim da sessão SSH que o iniciou
DIR=/mnt/us/painel
. "$DIR/config.sh"                      # SERVIDOR=http://IP:8080  TOKEN=...
PAC=/tmp/painel                          # imagens em RAM: /mnt/us some se o cabo USB virar pendrive
LOG=/tmp/painel.log
RTC=/sys/devices/platform/mxc_rtc.0/wakeup_enable   # mesmo mecanismo do kindle-dash
EIPS=/usr/sbin/eips
IP=$(echo "$SERVIDOR" | sed 's#^http://##; s#[:/].*##')

log() { echo "$(date -u '+%d %H:%M:%S') $*" >> "$LOG"; }
BAT=/sys/devices/system/yoshi_battery/yoshi_battery0/battery_current
# isCharging fica 0 em carregador de tomada sem dados (testado); corrente positiva = energia entrando
carregando() {
    [ "$(lipc-get-prop com.lab126.powerd isCharging)" = 1 ] && { echo 1; return; }
    [ "$(cat $BAT 2>/dev/null)" -gt 20 ] 2>/dev/null && echo 1 || echo 0
}
wifi() { lipc-set-prop com.lab126.cmd wirelessEnable "$1"; }

baixar() {
    ultimo_dl=$(date +%s)
    wifi 1
    n=0
    until ping -c 1 "$IP" >/dev/null 2>&1; do
        n=$((n + 1)); [ $n -ge 40 ] && break; sleep 1
    done
    bat=$(lipc-get-prop com.lab126.powerd battLevel)
    car=$(carregando)
    if wget -q -O /tmp/p.tar "$SERVIDOR/pacote.tar?t=$TOKEN&bateria=$bat&carregando=$car" \
       && [ -s /tmp/p.tar ]; then
        rm -f "$PAC"/*
        tar -xf /tmp/p.tar -C "$PAC"
        rm -f /tmp/p.tar
        read seg quando < "$PAC/info"
        date -u "$quando" >/dev/null     # acerta o relógio pelo PC
        proxima=$(( $(date +%s) + seg ))
        log "ok bateria=$bat carregando=$car proxima_em=${seg}s wifi_espera=${n}s"
    else
        proxima=$(( $(date +%s) + 300 ))
        log "falha (wifi_espera=${n}s), nova tentativa em 5 min"
    fi
    # Não desligar a Wi-Fi: com o framework parado, "wirelessEnable 1" liga o rádio mas não
    # reconecta (testado). No suspend o rádio já dorme; ao acordar reconecta (como o kindle-dash).
}

mkdir /tmp/painel.lock 2>/dev/null || { echo "ja rodando (apague /tmp/painel.lock se não)"; exit 1; }
mkdir -p "$PAC"
log "inicio"
/etc/init.d/framework stop >/dev/null 2>&1
lipc-set-prop com.lab126.powerd preventScreenSaver 1
proxima=0; ultimo_dl=0; trocas=99; ultimo=""; car_antes=$(carregando)

while [ ! -f /tmp/PARAR ] && [ ! -f "$DIR/PARAR" ] && [ ! -f "$DIR/DESLIGADO" ]; do
    car=$(carregando)
    [ "$car" = 1 ] && [ "$car_antes" != 1 ] && proxima=0   # ligou na tomada: atualiza já
    car_antes=$car
    agora=$(date +%s)
    # mínimo de 30 s entre downloads (isCharging oscila na tomada e zerava o prazo)
    [ "$agora" -ge "$proxima" ] && [ $((agora - ultimo_dl)) -ge 30 ] && baixar

    img="$PAC/$(date -u +%H%M).png"
    if [ -f "$img" ] && [ "$img" != "$ultimo" ]; then
        if [ $trocas -ge 10 ]; then $EIPS -f -g "$img"; trocas=0   # completo: tira fantasma
        else $EIPS -g "$img"; trocas=$((trocas + 1)); fi
        ultimo=$img
    fi

    espera=$(( 60 - $(date +%s) % 60 ))
    if [ -n "$DEBUG" ] || [ "$(carregando)" = 1 ]; then
        sleep $espera
    else
        sleep 2                               # deixa o e-ink terminar de desenhar
        alarme=$((espera - 2)); [ $alarme -lt 1 ] && alarme=1
        [ "$(cat $RTC)" -eq 0 ] && echo -n $alarme > $RTC
        echo mem > /sys/power/state           # dorme até o alarme
    fi
done

rm -f /tmp/PARAR "$DIR/PARAR"
rmdir /tmp/painel.lock
log "fim"
wifi 1
/etc/init.d/framework start >/dev/null 2>&1 &
