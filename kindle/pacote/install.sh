#!/bin/sh
# Roda como root em Menu → Settings → Menu → Update Your Kindle (pacote Update_painel_install.bin).
# Liga o painel no boot. painel.sh e config.sh vão para /mnt/us/painel pelo USB (instalador do PC).
# Montar o pacote (no Kindle, com o kindletool do USBNetwork), a partir desta pasta:
#   kindletool create ota2 -d kindle4 install.sh painel.init Update_painel_install.bin
LOG=/mnt/us/painel/instalacao.log
mkdir -p /mnt/us/painel
echo "$(date -u) instalando" >> $LOG
/usr/sbin/mntroot rw
cp -f "$(dirname "$0")/painel.init" /etc/init.d/painel
chmod 755 /etc/init.d/painel
ln -sf ../init.d/painel /etc/rc5.d/S99painel
/usr/sbin/mntroot ro
rm -f /mnt/us/painel/DESLIGADO
[ -f /mnt/us/painel/painel.sh ] && echo "$(date -u) ok" >> $LOG \
    || echo "$(date -u) ok, mas falta painel/painel.sh (copie pelo instalador do PC)" >> $LOG
exit 0
