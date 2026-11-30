# Fase 0 — Jailbreak do Kindle 4 (firmware 4.1.4) e SSH pela Wi-Fi

Objetivo: no fim, o PC entra no Kindle por `ssh` pela Wi-Fi e a tela mostra o PNG do servidor.

Legenda: ✅ confirmado nas fontes · ⚠️ **conferir no README do pacote** antes de executar (não consegui ler a fonte original).

Fontes: [MobileRead wiki – Kindle4NTHacking](https://wiki.mobileread.com/wiki/Kindle4NTHacking) · [tópico do jailbreak K4](https://www.mobileread.com/forums/showthread.php?t=191158) · [snapshots de hacks do NiLuJe](https://www.mobileread.com/forums/showthread.php?t=225030) · [tópico USBNetwork](https://www.mobileread.com/forums/showthread.php?t=88004) · [kindle-dash](https://github.com/pascalw/kindle-dash) · [FBInk](https://github.com/NiLuJe/FBInk)

---

## 0. Antes de começar

- [ ] Bateria acima de 50% (bom senso, não está nas fontes).
- [ ] Firmware: Menu → Settings → Menu → Device Info → **4.1.4**. ✅ O wiki diz que o método funciona de 4.0.0 a 4.1.4.
- [ ] Copiar a pasta `documents` do Kindle para o PC (backup). ✅ O wiki recomenda backup.
- [ ] Ler os avisos: o próprio autor do USBNetwork desaconselha quem não conhece linha de comando Linux. Aqui o risco é baixo porque os passos são guiados, mas existe. Recuperação de brick: Kubrick LiveCD (wiki).
- [ ] Cabo USB de dados (não só de carga).

## 1. Jailbreak ✅

1. Baixar **`kindle-k4-jailbreak-1.8.N.zip`** do [tópico t=191158](https://www.mobileread.com/forums/showthread.php?t=191158) (ou `kindle-k4-jailbreak-1.8.N-r18977.tar.xz` do [índice de snapshots](https://www.mobileread.com/forums/showthread.php?t=225030)). Exige conta grátis no MobileRead para baixar anexos.
2. Ligar o Kindle no PC → aparece como pendrive.
3. Extrair o zip e copiar para a **raiz** do Kindle:
   - `data.tar.gz`
   - `ENABLE_DIAGS`
   - pasta `diagnostic_logs`
4. Ejetar o Kindle com segurança no Windows e desconectar o cabo.
5. Reiniciar: **Menu → Settings → Menu → Restart**.
6. Ele entra no modo **Diagnostics**. Escolher **`D) Exit, Reboot or Disable Diags`**.
7. Escolher **`R) Reboot System`** e depois **`Q) To continue`**.
8. Esperar ~20 s: aparece a tela de Jailbreak, depois reinicia normal.
9. **Sucesso** = um livro chamado **"You are Jailbroken"** na biblioteca.

> Se travar na tela de diagnóstico no passo 7 (um usuário relatou em 2012): segurar o botão liga/desliga ~20 s para forçar reinício e repetir.

## 2. USBNetwork (SSH) ✅ pacote · ⚠️ instalação

1. Baixar **`kindle-usbnetwork-0.57.N-k4.zip`** do [tópico t=88004](https://www.mobileread.com/forums/showthread.php?t=88004).
2. ⚠️ Abrir o **`README_FIRST.txt`** do zip e seguir. O procedimento esperado para K4 é:
   - copiar o `Update_usbnetwork_..._k4_install.bin` para a raiz do Kindle;
   - ejetar → **Menu → Settings → Menu → Update Your Kindle**.
   - ⚠️ O índice de snapshots diz que pacotes novos usam o **MR Package Installer (MRPI)** até em K4. Se o README pedir MRPI, instalar MRPI antes (mesmo índice).
3. Não forçar a atualização reiniciando no meio. ✅ (aviso do tópico)

## 3. SSH pela Wi-Fi, com chave ⚠️

Tudo aqui é feito com o Kindle como pendrive (sem precisar de senha root).

1. No PC, criar chave SSH só para o Kindle:
   ```powershell
   ssh-keygen -t rsa -b 2048 -f "$env:USERPROFILE\.ssh\kindle" -N ''
   ```
   ✅ Testado: o Dropbear do USBNetwork 0.57 é de 2015 → só RSA. **Não** usar `-N '""'`: no PowerShell 7 isso grava a senha literal `""` e o login falha depois de "Server accepts key".
2. Copiar o conteúdo de `kindle.pub` para o **arquivo** **`usbnet/etc/authorized_keys`** no Kindle. ✅ Testado: tem que ser arquivo (não pasta com o `.pub` dentro), com quebra de linha Unix.
3. ⚠️ Em **`usbnet/etc/config`**, ligar SSH pela Wi-Fi. Nas versões que conheço a opção é `K3_WIFI="true"` (nome herdado do Kindle 3, vale para K4) — **confirmar o nome no README/no próprio arquivo**; os comentários dele explicam cada opção.
4. ⚠️ Para o SSH subir sozinho no boot: criar arquivo vazio **`usbnet/auto`** (confirmar no README).
5. No roteador: reserva DHCP (IP fixo) para o Kindle. Wi-Fi **2.4 GHz WPA2**.
6. Conectar o Kindle na Wi-Fi (Menu → Settings → Wi-Fi), reiniciar, e no PC:
   ```powershell
   ssh -i "$env:USERPROFILE\.ssh\kindle" root@IP_DO_KINDLE
   ```
   Senha root padrão não existe (é derivada do número de série); por isso a chave. ✅ wiki

Notas ✅ (wiki):
- Sistema de arquivos raiz é somente leitura: `mntroot rw` para escrever, `mntroot ro` depois. Nosso projeto não precisa — tudo fica em `/mnt/us`.
- Pelo cabo USB (sem Wi-Fi), o Kindle fica em `192.168.15.244` e o PC deve usar `192.168.15.201/24`.

## 4. FBInk ✅

- Baixar **`FBInk-v1.25.0-kindle.tar.gz`** (ou mais novo) do [tópico t=299620](https://www.mobileread.com/forums/showthread.php?t=299620). Também vem junto nos snapshots do USBNetwork.
- Copiar o binário `fbink` para `/mnt/us/painel/bin/` (pasta nossa).
- ✅ FBInk **não gira texto por software** no Kindle → o relógio em paisagem será feito com 11 imagens prontas (0–9 e ":") já giradas, geradas pelo servidor e coladas com `fbink -g`. Fica para a Fase 2.

## 5. Teste final da Fase 0

Com o servidor rodando no PC (`servidor\.venv\Scripts\python servidor\servidor.py`) e o firewall liberado:

```sh
# dentro do Kindle (via ssh)
wget -O /tmp/p.png "http://IP_DO_PC:8080/painel.png?t=SEU_TOKEN" && eips -c && eips -g /tmp/p.png
```

✅ Fase 0 pronta quando o painel aparecer na tela do Kindle. Se a imagem ficar de cabeça para baixo em relação aos botões, trocar `"rotacao": 90` por `270` no `config.local.json`.

> Por enquanto o framework do Kindle continua rodando e pode desenhar por cima (protetor de tela). Parar o framework, suspensão com `rtcwake` e relógio ficam na Fase 2 — o README do kindle-dash não documenta esses detalhes, vou montar e testar com você.

## 6. Desfazer / cuidados

- ✅ Nunca renomear `/etc/uks` sem lembrar de desfazer: bloqueia atualizações (erro U007).
- Para tirar o jailbreak, os pacotes trazem `Update_..._uninstall.bin` (mesmo processo do "Update Your Kindle").
