#!/usr/bin/env python3
"""Prueft eine von build_ms42.py erzeugte Bin gegen die Serien-Basis.

    python verify_ms42.py basis.bin gepatcht.bin

- Aenderungen nur in Slot-Bereich, Code-Bereich und an den 13 CALLS-Stellen
- jeder Hook ist CALLS 06:<Wrapper>, der Wrapper springt in die richtige Interpolation
- die beiden Slot-Zeiger jedes Wrappers zeigen auf Kopien, die den Seriendaten entsprechen
"""
import sys

import build_ms42 as b


def le16(d, a):
    return d[a] | (d[a + 1] << 8)


def main():
    base = open(sys.argv[1], 'rb').read()
    pat = open(sys.argv[2], 'rb').read()
    fails = []

    lay, slot_end = b.slot_layout()
    allowed = [(b.SLOT_FILE, slot_end)]
    allowed += [(site + 4, site + 8) for _nm, site, _a, _ip, _s in b.MAPS]
    allowed += [(b.SITE_RPM, b.SITE_RPM + 4), (b.SITE_TASK, b.SITE_TASK + 4)]
    allowed += [(b.STAMP_FILE, b.STAMP_FILE + 8)]
    stamp = pat[b.STAMP_FILE:b.STAMP_FILE + 8]
    if stamp != b'\xff' * 8:
        if stamp[:4] != b'MSRV' or stamp[6] != ord('2'):
            fails.append('Release-Stempel @%05X ungueltig: %s' % (b.STAMP_FILE, stamp.hex()))
        else:
            print('Release-Stempel: R%d.%d (Produkt MS42)' % (stamp[4] | stamp[5] << 8, stamp[7]))
    task = pat[b.SITE_TASK:b.SITE_TASK + 4] != base[b.SITE_TASK:b.SITE_TASK + 4]
    if task:
        if pat[b.SITE_TASK] != 0xDA or pat[b.SITE_TASK + 1] != b.CODE_SEG:
            fails.append('Takt-Hook ist kein CALLS %02X' % b.CODE_SEG)
        else:
            t = b.CODE_SEG * 0x10000 + le16(pat, b.SITE_TASK + 2)
            # ms_task muss den Originalbefehl zuerst ausfuehren
            if pat[t:t + 4] != b.ORIG_TASK:
                fails.append('ms_task bei 0x%05X beginnt nicht mit dem Originalbefehl' % t)
            print('Bedienung: CALLS -> 0x%05X' % t)
    if pat[b.SITE_RPM:b.SITE_RPM + 4] != base[b.SITE_RPM:b.SITE_RPM + 4]:
        if pat[b.SITE_RPM] != 0xDA or pat[b.SITE_RPM + 1] != b.CODE_SEG:
            fails.append('Drehzahl-Hook ist kein CALLS %02X' % b.CODE_SEG)
        elif task:
            h = b.CODE_SEG * 0x10000 + le16(pat, b.SITE_RPM + 2)
            # rpm_ov: MOVBZ R4,[FBHOLD] ... MOV R12,[FA22] (Original-Load im Normalfall)
            if pat[h:h + 4] != bytes([0xC2, 0xF4]) + b.u16(b.R_FBHOLD):
                fails.append('Nadel-Helfer bei 0x%05X hat unerwartetes Muster' % h)
            elif b.ORIG_RPM not in pat[h:h + 0x20]:
                fails.append('Nadel-Helfer bei 0x%05X laedt die echte Drehzahl nicht' % h)
            else:
                print('Nadel-Hook: CALLS -> 0x%05X, Stufenanzeige / echte Drehzahl' % h)
        else:
            h = b.CODE_SEG * 0x10000 + le16(pat, b.SITE_RPM + 2)
            # rpm_diag beginnt immer mit MOV R12,#n (E6 FC lo hi); fest = direkt RETS danach
            if pat[h:h + 2] != bytes.fromhex('e6fc'):
                fails.append('Drehzahl-Helfer bei 0x%05X hat unerwartetes Muster' % h)
            elif pat[h + 4:h + 6] == bytes.fromhex('db00'):
                print('Nadel-Hook: CALLS -> 0x%05X, feste Drehzahl %d' % (h, le16(pat, h + 2)))
            else:
                print('Nadel-Hook: CALLS -> 0x%05X, Eingangsanzeige (Basis %d)' % (h, le16(pat, h + 2)))
    changed = [a for a in range(len(base)) if base[a] != pat[a]]
    # Code darf ueberall im freien Teil von Segment 6 liegen (--code), aber nur auf vorher leerem Flash
    stray = [a for a in changed if not any(lo <= a < hi for lo, hi in allowed)
             and not (0x60C44 <= a < b.CODE_END and base[a] == 0xFF)]
    if stray:
        fails.append('Aenderungen ausserhalb der erlaubten Bereiche, erste bei 0x%05X (%d Byte)'
                     % (stray[0], len(stray)))

    for nm, site, adr, ip, size in b.MAPS:
        if pat[site + 4] != 0xDA or pat[site + 5] != b.CODE_SEG:
            fails.append('%s: Hook ist kein CALLS %02X' % (nm, b.CODE_SEG))
            continue
        w = b.CODE_SEG * 0x10000 + le16(pat, site + 6)
        # Wrapper-Muster: MOV R4,DPP1 | CMP R4,#14 | JMPR | (MOVBZ R4,[stage] / MOV R4,#k)
        #                 CMP R4,#1 | JMPR | MOV R12,#s1 | JMPS | CMP R4,#2 | JMPR | MOV R12,#s2 | JMPS
        if pat[w:w + 4] != bytes.fromhex('f2f402fe'):
            fails.append('%s: Wrapper beginnt nicht mit MOV R4,DPP1' % nm)
            continue
        s1 = le16(pat, w + 0x16)
        s2 = le16(pat, w + 0x24)
        for jmps in (w + 0x18, w + 0x26):
            if pat[jmps] != 0xFA or pat[jmps + 1] != b.INTERP_SEG or le16(pat, jmps + 2) != b.INTERP[ip]:
                fails.append('%s: JMPS bei 0x%05X zielt nicht auf %02X:%04X'
                             % (nm, jmps, b.INTERP_SEG, b.INTERP[ip]))
        src = b.stock_file(adr)
        for slot, lg in ((1, s1), (2, s2)):
            fo = b.PAGE14_FILE + (lg - 0x4000)
            if fo != lay[(nm, slot)]:
                fails.append('%s: Slot %d zeigt auf 0x%05X statt 0x%05X' % (nm, slot, fo, lay[(nm, slot)]))
            if pat[fo:fo + size] != base[src:src + size]:
                fails.append('%s: Slot-%d-Kopie weicht von Serie ab' % (nm, slot))
            if lg + size - 1 > 0x7FFF:
                fails.append('%s: Slot %d ragt ueber das DPP1-Fenster' % (nm, slot))

    print('Geaenderte Bytes: %d' % len(changed))
    if fails:
        for f in fails:
            print('FEHLER:', f)
        sys.exit(1)
    print('OK: %d Hooks, %d Slot-Kopien, keine Aenderung ausserhalb der Bereiche'
          % (len(b.MAPS), 2 * len(b.MAPS)))


if __name__ == '__main__':
    main()
