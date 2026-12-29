#!/usr/bin/env python3
"""
MS42 0110C6 — 3-Stufen Map-Switch, HRT Performance.

Hook-Prinzip: Die Serie laedt je Kennfeld `mov r12,#adr`
und ruft danach `CALLS 06:<Interpolation>`. Ersetzt wird nur dieser CALLS durch einen
Wrapper. Der setzt R12 je Stufe auf eine Slot-Kopie in Seite 0x14 und springt per
JMPS in die Serien-Interpolation (Tail-Call). Dadurch:
  - stack-neutral: belegt genau die 4 Byte des Serien-CALLS. Der System-Stack der
    MS42 hat nur 156 Byte (0xF640-0xF6DC), ein Ueberlauf endet im STOTRAP-Handler
    mit SRST, also in einer Reset-Schleife.
  - keine SFR-Schreibzugriffe: DPP1 ist zur Laufzeit konstant 0x14 (nur im Reset
    gesetzt). Der Wrapper prueft das nur und faellt sonst auf Serie zurueck.
  - nur R4 (Ausgang aller drei Interpolationen, nie Eingang) und R12 werden
    veraendert. Die 1D-Interpolation laesst R13/R5/R15 stehen, darauf darf sich
    der Aufrufer verlassen.

Schritt 2: Bedienung wie 069 (Bremse halten -> scharf, Pedal voll+los = naechste Stufe,
Bremse = fertig), Takt im DME1-Baustein (Hook A), Rueckmeldung ueber die Tachonadel (Hook B).
Die Stufe liegt in RAM (nach dem Boot 0 = Serie). --force-slot baut sie fest ein (ohne
Bedienung, Bench-Test der Wrapper). --bench: brake tap instead of throttle (Tisch ohne Drosselklappe).

    python build_ms42.py original.bin out.bin [--bench] [--force-slot=0|1|2] [--needle=U/min]
                         [--pedhi=0x2000 --pedlo=0x0800] [--pedal-diag] [--code=0x64000]

--pedhi/--pedlo setzen die Pedalschwellen (Rohwert E0AA). --pedal-diag (Testerversion): im
Bedienmodus zeigt die Nadel Stufe + Pedal/128, so laesst sich der Pedalbereich im Auto ablesen.

--needle setzt Hook B (Tachodrehzahl) – nur Tisch-Diagnose: Zahl = fester Wert,
--needle=inputs zeigt die inputs (1000 nichts, 2000 BLS, 3000 BLTS, 4000 beide, + Pedal/64).

Checksumme danach mit dem MS4x-Tool korrigieren. Nicht ungetestet ins Auto —
Bench-Test mit Recovery-Weg (Boot-Modus) ist Pflicht.
"""
import sys

import asm166
import version

FILE_SIZE = 0x80000
RESET_VEC = bytes.fromhex('fa006006')      # JMPS 00:0660 (MS42 0110C6)

# Code: freier Flash in Segment 6 (Serie frei ab 0x60C44). Die MS42-Patchlist legt LC/Ign-Cut
# bei 0x60C44-0x60CE3 und 0x61020-0x61057 ab -> Beginn mit Abstand auf 0x64000.
CODE_FILE = 0x64000
CODE_SEG = 0x06
CODE_BASE_OFF = 0x4000                     # (0x064000 & 0xFFFF)
CODE_END = 0x70000

# Slot-Kopien: Seite 0x14 (DPP1 = 0x14 -> logisch 0x4000-0x7FFF), frei 0x50786-0x51FFF
PAGE14_FILE = 0x50000
DPP1_PAGE = 0x14
SLOT_FILE = 0x50800
SLOT_END = 0x52000

# Kennfelder liegen im DPP2-Fenster 0x8000-0xBFFF, DPP2 = 0x13 -> Datei 0x4C000-0x4FFFF
DPP2_PAGE = 0x13

# Serien-Interpolationen (Segment 6): R12 = Kennfeld-Daten, Index/Bruch vorberechnet
# in 0xFA02/0xFA04/0xFA0E/0xFA0F/0xFA10, Ergebnis in R4.
INTERP_SEG = 0x06
INTERP = {'2d8': 0x0A0C, '2d16': 0x0AA4, '1d8': 0x09A4}

# name, Load site (mov r12,#adr), Serien-Adresse (logisch), Interpolation, Groesse (Byte)
# Groessen per Adress-Abstand der Nachbarkennfelder bestaetigt (z. B. ron91 -> ron98 = 320).
MAPS = [
    ('iga_ron98',   0x26FE8, 0xAF12, '2d8', 320),
    ('iga_ron91',   0x26FF2, 0xADD2, '2d8', 320),
    ('iga_puc',     0x27276, 0xB3A1, '2d8', 24),
    ('iga_accin',   0x27284, 0xB3B9, '2d8', 24),
    ('iga_pu',      0x27292, 0xB389, '2d8', 24),
    ('cam2in',      0x2CC70, 0x992C, '2d8', 36),
    ('cam1in',      0x2CC7C, 0x9744, '2d8', 36),
    ('cam2ex',      0x2CC94, 0x9908, '2d8', 36),
    ('cam1ex',      0x2CCA0, 0x9720, '2d8', 36),
    ('n_min_puc',   0x3EF6E, 0x95EA, '1d8', 6),
    ('n_min_accin', 0x3EF86, 0x95F0, '1d8', 6),
    ('ti1',         0x7030C, 0x852E, '2d16', 384),
    ('ti2',         0x70326, 0x86AE, '2d16', 384),
]

# RAM (externes RAM, DPP3 = 3). Der Boot loescht 0xC000-0xDFE3 -> Stufe startet mit 0.
R_STAGE = 0xD54C
DPP1_SFR = 0xFE02

# Nadel (Hook B): im DME1-Baustein (Funktion 0x13716) laedt `MOV R12,[FA22]` die Drehzahl
# fuer die Tachobotschaft 0x316 (FA22 = 1/min, danach x6,4 = CAN-Skala). Direkt danach ruft
# die Serie CALLS 06:0578 (ohne PUSH/CALLS) -> ein Helfer ohne PUSH/CALLS ist nie tiefer.
SITE_RPM = 0x13D86
ORIG_RPM = bytes.fromhex('f2fc22fa')       # MOV R12,[FA22]

# Takt (Hook A): `MOVB [EFE7],RL4` im selben DME1-Baustein, alle 10 ms (am Tisch gemessen,
# laeuft auch bei Zuendung an/Motor aus). Danach laedt die Serie R4/R12/R13 neu und wertet
# keine Flags aus -> frei sind R4, R12, R13. Direkt danach CALLS 06:03AA ohne PUSH/CALLS.
SITE_TASK = 0x13D62
ORIG_TASK = bytes.fromhex('f7f8e7ef')      # MOVB [EFE7],RL4

# Eingangssignale (aus dem Logging-Code der Community-Patchlist)
Q_FD02 = 0x01                              # bitadressierbares Wort 0xFD02 (Kurzadresse 0x01)
BIT_BLS, BIT_BLTS = 11, 13                 # FD02.11 Bremslichtschalter, FD02.13 Testschalter
PED = 0xE0AA                               # Pedalwert pvs_av, 0,00183 Grad/Bit (DPP3)
SPD = 0xC442                               # Geschwindigkeit vs, 8 Bit
RPM = 0xFA22                               # Drehzahl 1/min, 16 Bit

# Zustand im freien XRAM 0xD54C-0xD57F (statisch ohne Verweise, vom Boot geloescht -> alles 0)
R_STATE, R_TIMER, R_FBRPM = 0xD54D, 0xD54E, 0xD550
R_FBHOLD, R_DEB, R_PRESSED, R_BRKREL = 0xD552, 0xD553, 0xD554, 0xD555
# Der Boot loescht das XRAM nicht immer (am Tisch: Stufe ueberlebt 15 s stromlos). Wie bei der
# 069: Kennwort -> fehlt es (Kaltstart, Zufallsinhalt), Zustand und Stufe auf 0.
R_SIG, SIG = 0xD556, 0xA55A

# Release stamp (version.stamp, 8 Byte) in Seite 0x14 hinter den Slot-Kopien
STAMP_FILE = 0x51F00

# Bedienparameter (Takt 10 ms). Pedalschwellen in Prozent des 16-Bit-Werts wie bei der 069
# (dort 80 %/10 %). Bei der MS42 ist der Pedalbereich in Grad noch nicht gemessen, darum bewusst
# niedrig: 20 % gilt als getreten, unter 10 % als losgelassen.
P = {'ARM': 500,          # Bremse 5 s halten -> scharf
     'IDLETO': 3000,      # 30 s ohne Eingabe -> Ende
     'DEB': 5,            # Release and confirmation: 5 consecutive 10 ms ticks
     'FBHOLD': 100,       # Nadel nach der letzten Anzeige noch 1 s halten
     'RPMMAX': 300,       # Motor gilt unter 300 1/min als aus
     'PEDHI': 0x3333,     # 20 % = getreten
     'PEDLO': 0x199A,     # 10 % = losgelassen (wie 069)
     'FBR': (1000, 2000, 3000)}


def u16(v):
    return bytes([v & 0xFF, (v >> 8) & 0xFF])


def stock_file(adr):
    """Logische DPP2-Adresse eines Kennfelds -> Datei-Offset."""
    if not 0x8000 <= adr <= 0xBFFF:
        raise ValueError('Map 0x%04X outside DPP2 window' % adr)
    return DPP2_PAGE * 0x4000 + (adr & 0x3FFF)


def dpp1_logical(file_off):
    """Datei-Offset in Seite 0x14 -> logische Adresse im DPP1-Fenster."""
    if not PAGE14_FILE <= file_off < PAGE14_FILE + 0x4000:
        raise ValueError('0x%05X is outside page 0x14' % file_off)
    return 0x4000 | (file_off - PAGE14_FILE)


def slot_layout():
    """{(name, slot): Datei-Offset} fuer Slot 1 und 2. Wortgrenzen, weil die
    16-Bit-Interpolation Worte liest. Keine Kopie ueberschreitet das DPP1-Fenster."""
    lay = {}
    a = SLOT_FILE
    for slot in (1, 2):
        for nm, _site, _adr, _ip, size in MAPS:
            a = (a + 1) & ~1
            if dpp1_logical(a) + size - 1 > 0x7FFF:
                raise ValueError('Slot copy %s/%d exceeds DPP1 window' % (nm, slot))
            lay[(nm, slot)] = a
            a += size
    if a > SLOT_END:
        raise ValueError('Slot copies exceed 0x%05X-0x%05X' % (SLOT_FILE, SLOT_END))
    return lay, a


def brake_pressed(no):
    """MS42 0110C6 requires both processed brake switches high."""
    return [('JNB', Q_FD02, BIT_BLS, no), ('JNB', Q_FD02, BIT_BLTS, no)]


def logic(bench=False, pedal_diag=False):
    """Bedienung wie 069: Bremse ARM halten -> scharf, Nadel zeigt die Stufe. Bremse los,
    je Pedal voll+los eine Stufe weiter (0->1->2->0). Bremse erneut = fertig, sonst IDLETO.
    Nur bei Stillstand und Motor aus. bench=True (Tisch ohne Drosselklappe): ein Bremstipper
    ersetzt den Pedalzyklus, Ende nur ueber IDLETO.
    Komplett inline, kein PUSH/CALLS, nur R4/R12/R13 -> nie tiefer als die Serie an der Stelle."""
    pr = [('label', 'ms_task'),
          ('MOVBMR', 4, 0xEFE7),                     # Original: DME1 Byte 0
          ('MOVWRM', 4, R_SIG), ('CMPWRI', 4, SIG), ('JMPA', 'Z', 'mt_sig_ok'),
          ('MOVWRI', 4, 0)]
    pr += [('MOVWMR', 4, a) for a in range(R_STAGE, R_SIG, 2)]   # D54C-D555 = 0
    pr += [('MOVWRI', 4, SIG), ('MOVWMR', 4, R_SIG)]
    pr += [('label', 'mt_sig_ok'),
          ('MOVBZRM', 4, R_FBHOLD), ('CMPWRI', 4, 0), ('JMPR', 'Z', 'mt_ctx'),
          ('SUBS', 4, 1), ('MOVBMR', 4, R_FBHOLD),
          ('label', 'mt_ctx'),
          # nur bei Stillstand und Motor aus
          ('MOVBZRM', 4, SPD), ('CMPWRI', 4, 0), ('JMPA', 'NZ', 'mt_reset'),
          ('MOVWRM', 4, RPM), ('CMPWRI', 4, P['RPMMAX']), ('JMPA', 'NC', 'mt_reset'),
          ('MOVBZRM', 4, R_STATE), ('CMPWRI', 4, 1), ('JMPA', 'Z', 'mt_adjust')]
    # --- IDLE: Bremse halten zaehlt hoch ---
    pr += brake_pressed('mt_idle_rel')
    pr += [('MOVWRM', 4, R_TIMER), ('ADDS', 4, 1), ('MOVWMR', 4, R_TIMER),
           ('CMPWRI', 4, P['ARM']), ('JMPA', 'C', 'mt_done'),
           ('MOVBRI', 4, 1), ('MOVBMR', 4, R_STATE),
           ('MOVBRI', 4, 0), ('MOVBMR', 4, R_BRKREL), ('MOVBMR', 4, R_DEB), ('MOVBMR', 4, R_PRESSED),
           ('MOVWRI', 4, P['IDLETO']), ('MOVWMR', 4, R_TIMER),
           ('JMPA', 'UC', 'mt_show'),
           ('label', 'mt_idle_rel'),
           ('MOVWRI', 4, 0), ('MOVWMR', 4, R_TIMER),
           ('JMPA', 'UC', 'mt_done'),
           # --- ADJUST ---
           ('label', 'mt_adjust'),
           ('MOVWRM', 4, R_TIMER), ('SUBS', 4, 1), ('MOVWMR', 4, R_TIMER),
           ('JMPR', 'NZ', 'mt_adj_cont'),
           ('MOVBRI', 4, 0), ('MOVBMR', 4, R_STATE),   # Zeit abgelaufen, Nadel laeuft aus
           ('JMPA', 'UC', 'mt_done'),
           ('label', 'mt_adj_cont')]
    # D555 is the confirmed release latch. D553 counts only the opposite
    # stable level. A disagreement breaks the streak and skips pedal input.
    pr += [('JNB', Q_FD02, BIT_BLS, 'mt_bls_low'),
           ('JNB', Q_FD02, BIT_BLTS, 'mt_break_streak'),
           ('MOVBZRM', 4, R_BRKREL), ('CMPWRI', 4, 0),
           ('JMPR', 'NZ', 'mt_count_edge'),
           ('label', 'mt_break_streak'),
           ('MOVBRI', 4, 0), ('MOVBMR', 4, R_DEB),
           ('JMPA', 'UC', 'mt_show'),
           ('label', 'mt_bls_low'),
           ('JB', Q_FD02, BIT_BLTS, 'mt_break_streak'),
           ('MOVBZRM', 4, R_BRKREL), ('CMPWRI', 4, 0),
           ('JMPA', 'NZ', 'mt_adj_nobrake'),
           ('label', 'mt_count_edge'),
           ('MOVBZRM', 4, R_DEB), ('ADDS', 4, 1), ('MOVBMR', 4, R_DEB),
           ('CMPWRI', 4, P['DEB']), ('JMPA', 'C', 'mt_show'),
           ('MOVBZRM', 4, R_BRKREL), ('CMPWRI', 4, 0),
           ('JMPR', 'Z', 'mt_adj_nobrake'),
           ('MOVBRI', 4, 0), ('MOVBMR', 4, R_DEB), ('MOVBMR', 4, R_BRKREL)]
    if bench:
        pr += [('MOVBRI', 4, 1), ('MOVBMR', 4, R_PRESSED)]
    else:
        pr += [('MOVBMR', 4, R_STATE),
               ('MOVWRI', 4, 0), ('MOVWMR', 4, R_TIMER)]
    pr += [('JMPA', 'UC', 'mt_show'),
           ('label', 'mt_adj_nobrake'),
           ('MOVBRI', 4, 1), ('MOVBMR', 4, R_BRKREL),
           ('MOVBRI', 4, 0), ('MOVBMR', 4, R_DEB)]
    if not bench:
        pr += [('MOVWRM', 4, PED), ('CMPWRI', 4, P['PEDHI']), ('JMPR', 'C', 'mt_chk_lo'),
               ('MOVBRI', 4, 1), ('MOVBMR', 4, R_PRESSED),
               ('JMPA', 'UC', 'mt_show'),
               ('label', 'mt_chk_lo')]
    pr += [('MOVBZRM', 4, R_PRESSED), ('CMPWRI', 4, 0), ('JMPA', 'Z', 'mt_show')]
    if not bench:
        pr += [('MOVWRM', 4, PED), ('CMPWRI', 4, P['PEDLO']), ('JMPA', 'NC', 'mt_show')]
    pr += [('MOVBZRM', 4, R_STAGE), ('ADDS', 4, 1),             # naechste Stufe
           ('CMPWRI', 4, 3), ('JMPR', 'C', 'mt_st_ok'),
           ('MOVWRI', 4, 0),
           ('label', 'mt_st_ok'),
           ('MOVBMR', 4, R_STAGE),
           ('MOVBRI', 4, 0), ('MOVBMR', 4, R_PRESSED),
           ('MOVWRI', 4, P['IDLETO']), ('MOVWMR', 4, R_TIMER),
           # --- Nadel auf die aktive Stufe ---
           ('label', 'mt_show'),
           ('MOVBZRM', 4, R_STAGE),
           ('MOVWRI', 12, P['FBR'][0]), ('CMPWRI', 4, 1), ('JMPR', 'C', 'mt_fb'),
           ('MOVWRI', 12, P['FBR'][1]), ('CMPWRI', 4, 1), ('JMPR', 'Z', 'mt_fb'),  # MOV setzt Flags
           ('MOVWRI', 12, P['FBR'][2]),
           ('label', 'mt_fb')]
    if pedal_diag:
        # Testerversion: Nadel = Stufe + Pedal/128 (0..511) -> Pedalbereich im Auto ablesbar
        pr += [('MOVWRM', 13, PED), ('SHRI', 13, 7), ('ADDWRR', 12, 13)]
    pr += [('MOVWMR', 12, R_FBRPM),
           ('MOVBRI', 4, P['FBHOLD']), ('MOVBMR', 4, R_FBHOLD),
           ('JMPA', 'UC', 'mt_done'),
           # --- Fahrt/Motor an: Bedienung abbrechen, echte Drehzahl sofort ---
           ('label', 'mt_reset'),
           ('MOVBRI', 4, 0), ('MOVBMR', 4, R_STATE), ('MOVBMR', 4, R_FBHOLD),
           ('MOVWRI', 4, 0), ('MOVWMR', 4, R_TIMER),
           ('label', 'mt_done'),
           ('RETS',)]
    # Hook B: Tachodrehzahl. Nur R12 (Ausgang) und R4.
    pr += [('label', 'rpm_ov'),
           ('MOVBZRM', 4, R_FBHOLD), ('CMPWRI', 4, 0), ('JMPR', 'Z', 'ro_real'),
           ('MOVWRM', 12, R_FBRPM), ('RETS',),
           ('label', 'ro_real'),
           ('MOVWRM', 12, RPM), ('RETS',)]
    bad = {ins[0] for ins in pr} & {'PUSHR', 'PUSHPSW', 'CALLS', 'CALLSL', 'CALLR'}
    if bad:
        raise ValueError('Control logic must not use the stack: %s' % sorted(bad))
    return pr


def program(lay, force_slot=None, needle=None, bench=False, pedal_diag=False):
    pr = []
    if force_slot is None and needle is None:
        pr += logic(bench, pedal_diag)
    if needle == 'inputs':
        # DIAG: Nadel zeigt die Eingaenge: 1000 + 1000*BLS + 2000*BLTS + Pedalwert/64.
        # Nur R12 (Ausgang), R4, R13 – die Serie laedt beide direkt danach neu. Kein PUSH/CALLS.
        pr += [('label', 'rpm_diag'),
               ('MOVWRI', 12, 1000),
               ('JNB', Q_FD02, BIT_BLS, 'ri_nobls'),
               ('MOVWRI', 4, 1000), ('ADDWRR', 12, 4),
               ('label', 'ri_nobls'),
               ('JNB', Q_FD02, BIT_BLTS, 'ri_nobts'),
               ('MOVWRI', 4, 2000), ('ADDWRR', 12, 4),
               ('label', 'ri_nobts'),
               ('MOVWRM', 13, PED), ('SHRI', 13, 6), ('ADDWRR', 12, 13),
               ('RETS',)]
    elif needle is not None:
        # DIAG: Tachodrehzahl fest auf `needle` (Beweis des Nadel-Pfads am Tisch)
        pr += [('label', 'rpm_diag'), ('MOVWRI', 12, needle), ('RETS',)]
    for i, (nm, _site, _adr, ip, _size) in enumerate(MAPS):
        tgt = INTERP[ip]
        pr += [('label', 'w_' + nm),
               ('MOVWRM', 4, DPP1_SFR),             # R4 = DPP1
               ('CMPWRI', 4, DPP1_PAGE),
               ('JMPR', 'NZ', 'w_%s_s' % nm)]       # unerwarteter Kontext -> Serie
        if force_slot is None:
            pr += [('MOVBZRM', 4, R_STAGE)]
        else:
            pr += [('MOVWRI', 4, force_slot)]
        pr += [('CMPWRI', 4, 1), ('JMPR', 'NZ', 'w_%s_2' % nm),
               ('MOVWRI', 12, dpp1_logical(lay[(nm, 1)])),
               ('JMPS', INTERP_SEG, tgt),
               ('label', 'w_%s_2' % nm),
               ('CMPWRI', 4, 2), ('JMPR', 'NZ', 'w_%s_s' % nm),
               ('MOVWRI', 12, dpp1_logical(lay[(nm, 2)])),
               ('label', 'w_%s_s' % nm),
               ('JMPS', INTERP_SEG, tgt)]        # Serie: R12 noch vom Aufrufer
    return pr


def check_base(d):
    """Prueft, ob d eine patchbare MS42-0110C6-Serien-Bin ist. -> (ok, grund)"""
    if len(d) != FILE_SIZE:
        return False, 'Expected a 512 KiB file (got %d bytes)' % len(d)
    if bytes(d[0:4]) != RESET_VEC:
        return False, 'Reset vector mismatch (not MS42 0110C6)'
    for nm, site, adr, ip, _size in MAPS:
        if bytes(d[site:site + 4]) != bytes([0xE6, 0xFC]) + u16(adr):
            return False, 'Load site %05X (%s) does not match' % (site, nm)
        if bytes(d[site + 4:site + 8]) != bytes([0xDA, INTERP_SEG]) + u16(INTERP[ip]):
            return False, ('Interpolation call %05X (%s) does not match '
                           '(different version or already patched)' % (site + 4, nm))
    if bytes(d[SITE_RPM:SITE_RPM + 4]) != ORIG_RPM:
        return False, 'RPM load site %05X does not match' % SITE_RPM
    if bytes(d[SITE_TASK:SITE_TASK + 4]) != ORIG_TASK:
        return False, 'Task site %05X does not match' % SITE_TASK
    return True, 'Stock MS42 0110C6 detected'


def patch(d, force_slot=None, needle=None, bench=False, pedal_diag=False):
    """Patch a validated 512 KiB MS42 image in place and return (log, info)."""
    ok, reason = check_base(d)
    if not ok:
        raise ValueError(reason)
    log = [reason]
    if set(d[STAMP_FILE:STAMP_FILE + version.STAMP_LEN]) != {0xFF}:
        raise ValueError('Release stamp area @%05X not empty' % STAMP_FILE)

    lay, slot_end = slot_layout()
    if set(d[SLOT_FILE:slot_end]) - {0xFF}:
        raise ValueError('Slot area 0x%05X-0x%05X not empty' % (SLOT_FILE, slot_end - 1))
    for nm, _site, adr, _ip, size in MAPS:
        src = stock_file(adr)
        for slot in (1, 2):
            dst = lay[(nm, slot)]
            d[dst:dst + size] = d[src:src + size]
    log.append('%d map copies (stock values) in 0x%05X-0x%05X'
               % (2 * len(MAPS), SLOT_FILE, slot_end - 1))

    code, labels = asm166.assemble(program(lay, force_slot, needle, bench, pedal_diag),
                                   CODE_BASE_OFF)
    if CODE_FILE + len(code) > CODE_END:
        raise ValueError('Insufficient free flash for code')
    if set(d[CODE_FILE:CODE_FILE + len(code)]) != {0xFF}:
        raise ValueError('Code area %05X-%05X not empty' % (CODE_FILE, CODE_FILE + len(code) - 1))
    d[CODE_FILE:CODE_FILE + len(code)] = code
    log.append('Code assembled: %d Byte @ %05X' % (len(code), CODE_FILE))

    for nm, site, _adr, _ip, _size in MAPS:
        d[site + 4:site + 8] = bytes([0xDA, CODE_SEG]) + u16(labels['w_' + nm])
    log.append('%d hooks installed (CALLS -> Wrapper)' % len(MAPS))
    if 'ms_task' in labels:
        d[SITE_TASK:SITE_TASK + 4] = bytes([0xDA, CODE_SEG]) + u16(labels['ms_task'])
        d[SITE_RPM:SITE_RPM + 4] = bytes([0xDA, CODE_SEG]) + u16(labels['rpm_ov'])
        log.append('Control task @%05X, needle @%05X%s' % (
            SITE_TASK, SITE_RPM, ' (BENCH: brake tap instead of throttle)' if bench else ''))
        if not bench:
            log.append('Throttle thresholds: pressed >= 0x%04X, released < 0x%04X%s' % (
                P['PEDHI'], P['PEDLO'], ', needle shows stage + Pedal/128' if pedal_diag else ''))
    if needle is not None:
        d[SITE_RPM:SITE_RPM + 4] = bytes([0xDA, CODE_SEG]) + u16(labels['rpm_diag'])
        log.append('DIAG: indicated rpm = %s (Hook B @%05X)'
                   % ('inputs (1000/2000/3000/4000 + Pedal/64)' if needle == 'inputs' else needle,
                      SITE_RPM))
    if force_slot is not None:
        log.append('DIAG: fixed stage %d (--force-slot)' % force_slot)
    d[STAMP_FILE:STAMP_FILE + version.STAMP_LEN] = version.stamp('ms42')
    log.append('Release stamp %s @%05X' % (version.TAG, STAMP_FILE))
    info = {'wrappers': {m[0]: labels['w_' + m[0]] for m in MAPS}, 'force_slot': force_slot,
            'labels': labels, 'release': version.TAG}
    return log, info


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    force = needle = None
    bench = '--bench' in sys.argv[1:]
    pedal_diag = '--pedal-diag' in sys.argv[1:]
    global CODE_FILE, CODE_BASE_OFF
    for a in sys.argv[1:]:
        if a.startswith('--') and a not in ('--bench', '--pedal-diag') and not a.startswith(
                ('--code=', '--pedhi=', '--pedlo=', '--force-slot=', '--needle=')):
            sys.exit('Unknown option: ' + a)
        if a.startswith('--code='):
            # Ausweichstelle, wenn Fremdcode (Community-Patchlist) bei 0x61000 liegt.
            # Der Code ist label-relativ, nur das Segment 6 muss bleiben.
            CODE_FILE = int(a.split('=', 1)[1], 0)
            CODE_BASE_OFF = CODE_FILE & 0xFFFF
            if CODE_FILE >> 16 != CODE_SEG or CODE_FILE & 1 or CODE_FILE < 0x60C44:
                print('ERROR: --code must be even and in free segment 6')
                sys.exit(1)
        if a.startswith('--pedhi='):
            P['PEDHI'] = int(a.split('=', 1)[1], 0)
        if a.startswith('--pedlo='):
            P['PEDLO'] = int(a.split('=', 1)[1], 0)
        if a.startswith('--force-slot='):
            force = int(a.split('=', 1)[1])
        if a.startswith('--needle='):
            v = a.split('=', 1)[1]
            needle = v if v == 'inputs' else int(v)
    if len(args) != 2 or force not in (None, 0, 1, 2) or (
            isinstance(needle, int) and not 0 <= needle <= 8000):
        print(__doc__)
        sys.exit(1)
    d = bytearray(open(args[0], 'rb').read())
    try:
        if not 0 < P['PEDLO'] < P['PEDHI'] <= 0xFFFF:
            raise ValueError('Invalid throttle thresholds (0 < pedlo < pedhi <= 0xFFFF)')
        log, info = patch(d, force, needle, bench, pedal_diag)
    except ValueError as e:
        print('ERROR:', e)
        sys.exit(2)
    open(args[1], 'wb').write(d)
    for line in log:
        print(' ', line)
    print('Written:', args[1], '- Correct the checksum with the MS4x tool!')


if __name__ == '__main__':
    main()
