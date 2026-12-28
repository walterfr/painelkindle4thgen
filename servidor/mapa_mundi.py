"""Mapa de dia e noite para a página Relógio, só com stdlib + Pillow e sem internet.

Continentes: Natural Earth 1:110m (domínio público), reduzidos a 800x400 em 1 bit.
Projeção equiretangular: x = longitude, y = latitude."""

import base64
import functools
import math
import zlib
from datetime import datetime, timezone

from PIL import Image

LARG, ALT = 800, 400


def _dias_j2000(utc):
    return (utc - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() / 86400


def _subponto(lon_ecl, lat_ecl, dias):
    """(lat, lon) em graus do ponto da Terra que tem o astro a pino."""
    lo, la, obl = math.radians(lon_ecl), math.radians(lat_ecl), math.radians(23.439)
    dec = math.asin(math.sin(la) * math.cos(obl) + math.cos(la) * math.sin(obl) * math.sin(lo))
    ra = math.atan2(math.sin(lo) * math.cos(obl) - math.tan(la) * math.sin(obl), math.cos(lo))
    sideral = 280.46062 + 360.98564737 * dias
    return math.degrees(dec), (math.degrees(ra) - sideral + 180) % 360 - 180


def sol(utc):
    n = _dias_j2000(utc)
    g = math.radians(357.528 + 0.9856003 * n)
    return _subponto(280.460 + 0.9856474 * n + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g), 0, n)


def lua(utc):
    """Fórmula curta: erro de até uns 2 graus, invisível nesta escala."""
    n = _dias_j2000(utc)
    m, f = math.radians(134.963 + 13.064993 * n), math.radians(93.272 + 13.229350 * n)
    return _subponto(218.316 + 13.176396 * n + 6.289 * math.sin(m), 5.128 * math.sin(f), n)


def xy(lat, lon):
    return round((lon + 180) / 360 * LARG), round((90 - lat) / 180 * ALT)


@functools.lru_cache(maxsize=2)
def _base(noite):
    terra = Image.frombytes("1", (LARG, ALT), zlib.decompress(base64.b85decode(_TERRA)))
    img = Image.new("L", (LARG, ALT), 102 if noite else 255)
    img.paste(0 if noite else 170, (0, 0), terra)
    return img


@functools.lru_cache(maxsize=8)
def _mapa(bloco):
    utc = datetime.fromtimestamp(bloco * 600, timezone.utc)
    dec, lon_sol = sol(utc)
    s, c = math.sin(math.radians(dec)), math.cos(math.radians(dec))
    cos_h = [math.cos(math.radians((i + 0.5) * 360 / 200 - 180 - lon_sol)) for i in range(200)]
    luz = bytearray()
    for j in range(100):
        lat = math.radians(90 - (j + 0.5) * 1.8)
        a, b = math.sin(lat) * s, math.cos(lat) * c
        # crepúsculo civil: do sol no horizonte até 6 graus abaixo (sen 6 = 0,105)
        luz.extend(round(255 * min(1, max(0, 1 + (a + b * h) / 0.105))) for h in cos_h)
    mascara = Image.frombytes("L", (200, 100), bytes(luz)).resize((LARG, ALT), Image.Resampling.BICUBIC)
    return Image.composite(_base(False), _base(True), mascara)


def mapa(quando):
    """Imagem L 800x400 do dia e da noite no instante dado; refeita a cada 10 min."""
    return _mapa(int(quando.timestamp() // 600)).copy()


_TERRA = (
    'c-rlq&u`zzb-;(FSNyh7H3AY~1ys<eKo7aqz#gIiim04=?SBy6+M|jTs24EA*}8yxDAv~i4Z3^mseeHcQ&^xb(4xw*hoU>K56&s3u?sAnr8%7+'
    '<d@{|%`bkxGKxe4B-TnKKb$vj-n@D9W{A*Txhr?&uH2RXho#`WzK!Q%&UvGL%D61I0C}h$tRP&Mtt0+KKbL*TvszbUwQYnJ4{y4E)z2UBYO9RT'
    '^>Zu2$HmP!j6;w*R}W1mh-P-(t8(}`<ur<s^Iyr9?nr$Zp3(o@O!TmdWW19PEwc%u|LbWEi7f@{>FFEdIiI5x6qQi7OW-Enh6B<XCA`hWEz{<x'
    'hh7i9an^)(p_C>32`j#uwfG<&!b|Yh#PWN9fzmIS6iA&}7#Y8=Ew={tK6&AhY>^UWu&hvvU=>P&v^Ud|K9>w+Fq#p=qK-io$!jF-Qc(+Q&JeM5'
    '596LevzqS(FnC%Lgxf^C^DZ*<%JPzg553BIk<l}7jayXE^%FeSiuCnM#{w-}{gKGFZO-!k>eRzX`!`P~ic#?A)Kw9L{-Rhj5|6BKI}FFl{PeH-'
    'iK8Y*`k$YC#wPdL>Ot7rzyuD+q<c_Sp>ab_UeQnzI$<;+EiNuPN;qloCpXM!beLhN#y4E+a_egG617R2R|R=Bc1mnwNSm4Z(Y*GI8wEdYFeg+z'
    '^JJ=6u&tFs%^y#DtEfX_AFql=T+yWbQz72Bd|D4sR9FhM_yXS;Mn~NBOB>^@dX3^!v{qK^lvOU@mp?5`!<LTft#4cnRhMdnc5^ydsA7-+Agfxw'
    'Gnq1YHXfR_F;4mS$DXZtbk6d1MS4-^)9$TBm$b5`PdQxlYxG?}*JoeLrb0!P_ZOvLHSkDu8GmkJu+ckp|DF9}UyFZ-R7%C<%cf9!;Bl|d_>G-$'
    'Ht{>@2b_OZNycx;^9JS8@evm#Zvee2hW}0*JA?CI<rB?mRKt}ye_Z32?Rm~pUD<Rlt7O!s38xN5OVmRQ@8d@L11YZx(JFjY&1&XxSE@nZ@Va=('
    'U8R{=Z&i_mqwKk0NSC2n8^y*jIjSOOs8E%6Gh`Q-I<;Tw>Bbw*vd8Mr#ayfUu_Ev4=wYx?Pd5INrK(}))#z)^9(EOa;%2-q%?252n5kzMGegqf'
    'z)rggVK+nEeF^^lUsMHqhN#ayL?%tn_>)e`ZQ&$5;|;dj0m7fun(-Ui_FuM>Ca(?m%Ub?{Q~1jELJj<teqtw~Vfdx8ibWVhI8qs`)Qx-;JMSf?'
    '7_?WbR%k-=Ae4b=!l7$xF=pzA_l#`l*}RqNkcT0@He8R9!zQ#kQ{7^yN3~X~MhY;HA?`W_8N%bOW!KQ}Ur&5zX><d{)Tw<&zYE%!V>yU^reB+x'
    'y}S%ZXd!^2LTTAMfyS&r_P`{9(N4Y1k!3__dUT*Ym}1JnQj&qse<l9+w`gW}*QPSf+rB%LhS6<NAmgTM%fvR?_cM!pS`Q*c9Hvp^X)kB_p9LU8'
    '(&-bPF#=`94oN>Ki08j+$y^smZ_#tpC+1=Gpr{`{vAF4Nn>?E_gcGm*uiu}=0L!xwitM(>>#4&Fh7eSbw1ne~6eS@_o3T-(=z8kj_x+}UA_usU'
    'X3k4U&iOFOLg?S0F=R~msqUK?aPe^^CaqqEdU`$*gZ|lM5Wrc-R2YDwMw!38he?(yX9vbKS@k*$Ol(LOj7YuhZ7Ti4hh}H&g=bC(gd>bH!FU;B'
    '2=U06Ce;Nph1Gl0K-A@kR7t>~A%#6KGKywnRizoTdI)xo{S4jYBL+cpM$;)8z&MlRb4Zit!`;c(^Z1Jt76E3OvOP|}@%O;aNDcaE1i;tx?D<SH'
    'kq+1Cv6s=9j1$wx)a4UkwIF-Z$e4Hf)IWwxS+!7{Xi^U#`i9w+kk`-s9?9RW`iZqs7{r*4fn|ZvXCZcd*TT4%j8tVYk0_CsoZ_Id<L4H}v7hl='
    'P8dTy9s-2o_9x2Aig^fwJPvi=+EKro4L>7qbROY5%X+l0{C5yT&kOm_%n)Um*Yl4^MQ=TfPOg^*<5d{rQ%4wXW<Z%S2nJ4`_JSEzil&TJ=mhPl'
    'bzQ;?O0dgW&@Rvm#nuqADQvoDu9o4A86O);o{QPy^x~U9hJCT{z)&g?I++@*G!W4q*aP9yE5GHFaX*65*jIP=rdNufGumTD1UPIGc<5X+9|uze'
    'W5sOh{jG{qSp1TsP=*cyz*l_R%1L#)1;&3dc+p!t<y2f;r{0LDZQ0y#O2I3bWRx~WiGu6#hC^@hl^(*L^}Y+_`|JlZURDr84O8e;G`~&FT67T1'
    'ctQcjYaNtVK^p5w8{Fni23_$*twUPEk)wspzp^iRV(!jgP%WOw&|RziK$`<mA-iS~j|Qq3L(+Du8)A(c9!=iLAn{U$s=xv7R_U>sj4<4nw4v=`'
    'VdO$(HG^fA-jS4OX?v)c+=_@nU4%2J%*3$F3>+)zn1hKJ({+zkszQBSto77zY*btsT8|p~dx=iP8fAT=mHQsh;Hn-hkWoQ@ry>IR@n?<BIckCS'
    'c%c>}LKzJDyPV^kV5T*&0VY&mysn&UkeP=eO_VT2hgr8K28|z&Wst>DkIa+6K(rq0rd1zv2TWC3IT@*!q59TAT9e*p01Ua#Y1gZXc;8W=Jyhhn'
    'N}8@72^6(zhOh#-9PaEMdVL+?GO2L)(vbIdrQ$<Dj22>4C^-^>=#2=}&n4p-btWRZ7)Y%e%IWEj>}!_siOWU9Fa~6vPvjNqr$4H!^Z&w~x0ZVt'
    '`|0p|tJ~vY5TC4`YKCajORL*+l{yn9v5zs-k6FV?4>M;DNb1Q(ECzOBmDL5laVBDU{7LR-h*$g3uRYlxu6(O>^oP{W_$l*b<G9ockDS@m9=rP1'
    'pS5exSs|S=Nb{Z98FeV5w%4-MDIeB|&q*kwaxgHrGlWW9dJ_Ady40%E2w`=bGi+xZdr}~u1TdTn=Kd6{Fb3a<k#spP^rI?(@y531=q@ky#G_0?'
    '7;G8iFMFM;eM9jObBtyDuy2dn<5F-AuRjMcPI`+}2Tb3qd`X+5M|o$e8qXByTG|3^i?ut;6|pn&sqYN?q5;|A1b2)_mD{6WDqY}3Oc-NrOtOw~'
    'x^k<Pjszr27^<TyhDWUw<Kp*XLM7`5J?<EX9)?QdX9t*n$%E3B#}B&hRs7h^Q28b7bf(ce0h!2U&v@XTIVjh?d^8(K_5v7}MaS58&wyIo^=bos'
    '6u>wkHghl)N}Kjg92%`0#dtf$c^HG4-R3ZC(}ZMXt<PK~eYc);e|ms|_TtFL@8!%BvAOQelV&{akgIUUDy=*t)b*qu4R-fHYO1Kp^L*rCyyzKZ'
    '*z>Y$ee>0fA>&VZP(7Fwt853!Xm$|_-5W*ah6Bvp?NP3UqZm@nYCB^mjA2I5))SswC#(p;*%_HBt5PylBD0G@MvO*vMRsas+%rudQ+exY6V9kK'
    ';}HtpEm)IU!Q7ERJjz6?RCli)qTn4^IvbDt^3=ts#|&*!s{K(~fqN*_j9t@Y&7#=7hmiL<x-|-ABo^<&WTd0?^mWU_E5YClx$;MtRW{iutd%=f'
    'w835&$f(hfarUUomJMTwd~<f;U(QYXSJ7KjP72j5XW{DGL@=;6w>s(mG+cdK|Lo(scXYBbBY4XtIHng+w0OoiLcyC91L{%rK6<x{LU%=6hC(0)'
    'ndK3elZ{xK@c|2NkbpLCn(1b*BgNRg2xVje^=PZ<j*~;pco51^cD?kZI~bcRk5qEn{k>3z9Hf$e^GpZ(x9CExhkCJnCzK(*lJxIAtGVbqT}?Y#'
    'DIHG!HHJ|<bNTJkPw2N9YQ}*|e)#c!1T(JW;Q3D<Q`hwTW}Q_}^>Tt#l<U8WV&wcSb?27!4DF38w~t<gZ{4Pn!JWorU>xfSix|!m#KLzZKYlTr'
    '-Q_k${y+!gFQt$3<8Vg%(;0(sOAk4{)H7k>0Ni)3ub3SqpQozX7zfJdIU6fLP&u6EKoV<=NBM4h#`a5p+0AEB9PDQ34xZf5h(iHpjLaHGdNgvI'
    'k7(RM6I10)tPB-3Rtt6qXfK*!cEU+m%*a@+lydE%SjGe*olatnRVB6R^7rByY|=yxvNG@|b(~fWjPY}Dxj#{^iP^x{YO^R>z%b*3JH!&J%2)%B'
    '(SAnjaNj3#Nh>*tY_`J4Z1J#K^b#C*lnSvhQrmJ;Bgf7<_7E9xT`IGMi?7Z^FKxEWFy1-;&&3RCWf&77@=E*S2jL9vWt8U55NQZ@cf${4Nx4^6'
    '23_csNCYDF78uyJN}0($hxLO9S!K51Hny#Fh(0bD$7mJLsBDa8?uSdp`6}3Jz}BX<t#pX^ikRX4HJ$ABS+?ToVhGQ@h?uTfS8lBhg=D}_?s~{r'
    '9oZiIt>q81w=G2436m!$yyTI(Ybt4KU4_Ui!T1JckH3<2q;U)idM5w_{VDr%^!i%q+(k@#n3A_93W(i03H^b13z@F!NJ|AB&nn0u>qzQHRJ|Yb'
    't)iQZ8j3fx@Bu#`l}emdtgOIk$ef|F$1ZhLxw>CQGD@I^z-Yw!Wh}85G^g}d7=6s=fw<%dl@Wc=WMJz8Gx;0+@3BfUJdf%hhC}GcWh+OqsZ~$}'
    'HkOg~7viu3x9p6}z8H_!`<La$rSo8)VeZ&E7W|7R2UJ}A!!{HD|Hr|;kBtG_R(z(WQ;Ko_mKfdi_WN?l>|W6F0oczo=L+-X;d)Ya5XC^@jQtb$'
    'VP7^z3-%m$Ki&yBpN!b@IYJn#Sf|09Bl{TX<_vE=M0WdOtYcz~g9GEf^%%5x1_S?4+QO`2^X^f!^HYLCENx+nqTM3H@+6^$XVDA_Ds?$unpUL}'
    'j2xjz<6eRc20tmS<vB2A+=S4^D7(1sy#956+`xlyV^V^@x9nEQr0vNA8N|b&Z~#Uf;1G7qp?w0|GZ1NQuU2;ZkXOpE1T{K^ebF3be5n$rDmcl&'
    'J`#eA8eFu}s?r3<W^yNkIT#}|dJ@>^Ai9JZiNV+pwC*5U9XMe%4|VL+7W#E7kGHimnr$!|3nPm=+8D!uk@XqOdF4>XGLF$iFw*h3wzHVAKIIc)'
    '<YPt}&ZsSnf;swa6?Ooug^~1)1mtZdQ$K?RGr&FQFvAGU9tShn5=OgOG`#<9QEtv4maJa~13UL!*co&ggGMk~*m^hMY9o$H<XtlwxDPM{xjtD`'
    'Lh|U)Jdi=b!z!|<<n1-1vNGHgiub{&BgXRz{{5Efv4D|nmEoNjZ6+&XXQZ)=!oJOR%M94?wcbg~=8R^m3<?UQ_D+mq7}jJ@52M<Mk!+jM!VhBJ'
    '$XW!Wff>|(Pn*RuDwyH8hoOk^!@+2sS)h3&gMp03eovoOPs4)%CHNp_zeh0evp5EHY4N}Ix$p~d1I~keAAQ6RP#pQQ%2(MdLK({T+(&Um2bF%Z'
    ')(RTHplC@UYsN)D0E;gDW=yAf4{nW-Mls4ojAYF?42b(IX4Ioq1kdz?Zpgp^^+0IhmzwB0S;NO@7BcYJkaXf<yerX$g;aq`zCp>Uugy1S;P=4D'
    'ZjsT={*%nxKQ?Fwtu5(4zXt~M8t4slwj4ei<S2g_>RVXyv31s@`?BvYwN@hrp<dg*TvmI~xzn}{ksFo7_m&@S&dBN|8-F4#iJwv3velg(s=lZv'
    'R^G8}a|ZLeqHI$}N&~-;bekpL!tk+ZW89Vte-E+>ZS(Vu7-72m@I5g8Y$FD`eZ6Xbdl*-@-Uku-pWC)2??G1h_3blA%r2zGA7;IMM!NYJwQQ5^'
    ')*JoTx6eQn-Icp?SMJJPxhucRC49sB^782R5r6O=M0NTe7z?L*D-`ufcXyeddU@18eHU#r{M3$9HVdlHpZ~Cp4?Mc3L8wnXO~hC9y3a#=C)^#s'
    '@+X=x%Ync3meeX$N4S^ZXIkpGMN40vSqXlNF;rNt=<LC0-vM+sa+3rhPF$0mtM$t>l*N9aV`Qvc!KMDANs@sbUnldF7Hqlmovfbh*0Fw=hXpYj'
    '=wK7F{%Bd3_eT~V#Vf=CMN9w<$~_-JbE;-;i1f08zPU>srwW&zv9I8SyU)fQ9|-CAfFIa>HT_2|;hxXV@Su+bB6!*D0s)^&CGiZKYRT02miC{Q'
    'i2opxvpo{p4u`zp8XHyzFJJ&w*p)kovE`Zt%~8*@dy<sbble5L-jG2pN%_fn0XJE`p{Vw9?|Y=1ii-HPqS&-|5Z`OuTcA`^24oKEahgD~1Tk*T'
    '>kHx&X2v(HM}QqD7BOn?1K5xuk}pCGgH*<_vl`Oh<O>U1JI;yo@5OS)FxWP*xvSS2h1BOZ;!BG>$Fk{{VBNRXlg+AOwM9(ri|;D5p;}oVAvPh3'
    'FP}6Eho@;bPkm++Z`$N8K`=EzSlBzJZH^rS0O89^8N{gY28fBU?C;v}jSAbyaf%si_ck!A0p)Y?>{q%vAKqF;^ikPtsnZcx-Yp#G?#f-cD|bbi'
    '-v0xS|F{t'
)
