#!/bin/sh
# Experimento: N ciclos de suspensão (acordando pelo rtc1) medindo quanto a rede leva para voltar.
# Uso: exp_wifi.sh IP_DO_PC [ciclos] [segundos]. Log em /mnt/us/painel/exp.log
L=/mnt/us/painel/exp.log
IP=$1; N=${2:-5}; S=${3:-55}
A=/sys/class/rtc/rtc1
log() { echo "$(date -u +%H:%M:%S) $*" >> $L; }
cm() { lipc-get-prop com.lab126.wifid cmState; }
log "inicio"
n=1
while [ $n -le $N ]; do
    echo 0 > $A/wakealarm
    echo $(( $(cat $A/since_epoch) + S )) > $A/wakealarm
    echo mem > /sys/power/state
    t0=$(date +%s); r=FALHA
    while [ $(( $(date +%s) - t0 )) -lt 90 ]; do
        ping -c 1 "$IP" >/dev/null 2>&1 && { r=ok; break; }
        sleep 1
    done
    log "ciclo $n: rede=$r em $(( $(date +%s) - t0 ))s cm=$(cm)"
    [ $r = FALHA ] && { lipc-set-prop com.lab126.cmd ensureConnection wifi; log "  ensureConnection"; }
    n=$((n + 1))
done
log "fim"
