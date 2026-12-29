#!/usr/bin/env python3
"""XDF fuer den MS42-Map-Switch aus der MS42-0110C6-Basis-XDF (MS4X Dev Team, ENG_512K).
    python make_xdf_ms42.py Siemens_MS42_0110C6_ENG_512K_v1.3.xdf MS42_mapswitch.xdf

Wie bei der 069: je Slot die 13 umgeschalteten Kennfelder (Slot 1 = Serienstelle, Slot 2/3 = Kopien
in Seite 0x14), Achsen teilen sich alle Slots. Dazu Setup mit der Release-Nummer. Die Bedienparameter
(Haltezeit, Pedalschwellen, Nadelwerte) sind bei der MS42 fest im Code und stehen nicht in der XDF.

Die Basis-XDF rechnet mit BASEOFFSET 0x48000: XDF-Adresse = Dateiversatz - 0x48000.
"""
import re
import sys

import build_ms42 as b
import version

XDF_BASE = 0x48000

# Patcher-Name -> (Titel in der Basis-XDF, Kurzname, Beschreibung)
TITLES = {
    'iga_ron98':   ('ip_iga_ron_98_pl_ivvt__n__maf', 'iga_ron98', 'Ignition advance RON98 part/full load'),
    'iga_ron91':   ('ip_iga_ron_91_pl_ivvt__n__maf', 'iga_ron91', 'Ignition advance RON91 part/full load'),
    'iga_puc':     ('ip_iga_puc__n__tco', 'iga_puc', 'Ignition advance on overrun with fuel cut-off (pops)'),
    'iga_accin':   ('ip_iga_accin_puc__n__tco', 'iga_accin',
                    'Ignition advance on overrun with fuel cut-off, A/C on (pops)'),
    'iga_pu':      ('ip_iga_pu__n__tco', 'iga_pu', 'Ignition advance on overrun (pops)'),
    'cam2in':      ('ip_cam_sp_tco_2_in_is__n__maf_ivvt', 'cam_tco2_in', 'Camshaft setpoint overrun intake (set 2)'),
    'cam1in':      ('ip_cam_sp_tco_1_in_is__n__maf_ivvt', 'cam_tco1_in', 'Camshaft setpoint overrun intake (set 1)'),
    'cam2ex':      ('ip_cam_sp_tco_2_ex_is__n__maf_ivvt', 'cam_tco2_ex', 'Camshaft setpoint overrun exhaust (set 2)'),
    'cam1ex':      ('ip_cam_sp_tco_1_ex_is__n__maf_ivvt', 'cam_tco1_ex', 'Camshaft setpoint overrun exhaust (set 1)'),
    'n_min_puc':   ('ip_n_min_puc__tco', 'n_min_puc', 'Min RPM for trailing-throttle fuel cut-off (pops: cut later)'),
    'n_min_accin': ('ip_n_min_accin_puc__tco', 'n_min_accin',
                    'Min RPM for trailing-throttle fuel cut-off, A/C on (pops: cut later)'),
    'ti1':         ('ip_ti_tco_2_pl_ivvt_1__n__maf', 'ti_bank1', 'Injection time bank 1 part/full load'),
    'ti2':         ('ip_ti_tco_2_pl_ivvt_2__n__maf', 'ti_bank2', 'Injection time bank 2 part/full load'),
}
# Reihenfolge im Baum: Zuendung, Einspritzung, Schub/Pops, Nocke
ORDER = ['iga_ron98', 'iga_ron91', 'ti1', 'ti2', 'iga_pu', 'iga_puc', 'iga_accin',
         'n_min_puc', 'n_min_accin', 'cam1in', 'cam1ex', 'cam2in', 'cam2ex']

SLOTS = [(1, 0xF4, 245, 0, 'Slot 1 (Stock)'),
         (2, 0xF5, 246, 1, 'Slot 2 (Stage 1)'),
         (3, 0xF6, 247, 2, 'Slot 3 (Stage 2)')]
CAT_SETUP_IDX, CAT_SETUP = 0xF7, 248

CONST = '''  <XDFCONSTANT uniqueid="0x%X" vislevel="1" flags="0xC">
    <title>%s</title>
    <description>%s</description>
    <CATEGORYMEM index="0" category="%d"/>
    <EMBEDDEDDATA mmedtypeflags="0x02" mmedaddress="0x%X" mmedelementsizebits="%d" mmedmajorstridebits="0" mmedminorstridebits="0"/>
    <units>%s</units>
    <decimalpl>0</decimalpl><datatype>0</datatype><unittype>0</unittype><DALINK index="0"/>
    <MATH equation="%s"><VAR id="X"/></MATH>
  </XDFCONSTANT>
'''


def extract(xml, title):
    m = re.search(r'( *<XDFTABLE\b[^>]*>\s*<title>' + re.escape(title) + r'</title>.*?</XDFTABLE>\n)', xml, re.S)
    if not m:
        raise ValueError('Table missing from base XDF: ' + title)
    return m.group(1)


def z_addr(block):
    return int(re.findall(r'mmedaddress="(0x[0-9A-Fa-f]+)"', block)[-1], 16)


def emit_map(xml, src, addr, title, cat, desc, uid):
    """Serien-Tabelle klonen: Titel, Datenort (z-Achse), Kategorie, Beschreibung, uniqueid."""
    blk = extract(xml, src).replace('<title>%s</title>' % src, '<title>%s</title>' % title, 1)
    az = list(re.finditer(r'mmedaddress="0x[0-9A-Fa-f]+"', blk))[-1]
    blk = blk[:az.start()] + 'mmedaddress="0x%X"' % addr + blk[az.end():]
    blk = re.sub(r'(<XDFTABLE\b[^>]*?uniqueid=")0x[0-9A-Fa-f]+(")',
                 lambda m: m.group(1) + '0x%X' % uid + m.group(2), blk, count=1)
    if '<CATEGORYMEM' in blk:
        blk = re.sub(r'(<CATEGORYMEM[^>]*category=")\d+(")', r'\g<1>%d\g<2>' % cat, blk, count=1)
        blk = re.sub(r'\s*<CATEGORYMEM index="[1-9]\d*"[^>]*/>', '', blk)   # nur der eine Slot-Ordner
    else:
        blk = blk.replace('</title>', '</title>\n    <CATEGORYMEM index="0" category="%d" />' % cat, 1)
    if '<description>' in blk:
        blk = re.sub(r'<description>.*?</description>', '<description>%s</description>' % desc,
                     blk, count=1, flags=re.S)
    else:
        blk = blk.replace('</title>', '</title>\n    <description>%s</description>' % desc, 1)
    return blk


def mark_switched(xml):
    """Serien-Tabellen der geschalteten Kennfelder kennzeichnen (gelten nur in Slot 1)."""
    note = ('[MAP SWITCH] This map is switched. The original is ONLY used in slot 1 (stock) and is '
            'the same data as MAP SWITCH - Slot 1 (Stock). For slot 2/3 edit the copies in the '
            'MAP SWITCH - Slot 2 (Stage 1) / Slot 3 (Stage 2) categories. Axes are shared.')
    for nm in ORDER:
        src = TITLES[nm][0]
        blk = extract(xml, src)
        nb = blk.replace('<title>%s</title>' % src, '<title>%s [MAP SWITCH - slot 1 only]</title>' % src, 1)
        if '<description>' in nb:
            nb = re.sub(r'<description>(.*?)</description>',
                        lambda d: '<description>%s Original: %s</description>' % (note, d.group(1)),
                        nb, count=1, flags=re.S)
        else:
            nb = nb.replace('</title>', '</title>\n    <description>%s</description>' % note, 1)
        xml = xml.replace(blk, nb, 1)
    return xml


def build_xdf(xml, verbose=False):
    used = {int(u, 16) for u in re.findall(r'uniqueid="(0x[0-9A-Fa-f]+)"', xml)}
    nxt = [max(used) + 0x100]

    def newid():
        nxt[0] += 1
        return nxt[0] - 1

    lay, _end = b.slot_layout()
    stock = {m[0]: b.stock_file(m[2]) for m in b.MAPS}
    blocks = []
    for slot, _idx, cat, stage, sname in SLOTS:
        for nm in ORDER:
            src, short, func = TITLES[nm]
            if stage == 0:
                addr = stock[nm] - XDF_BASE
                if z_addr(extract(xml, src)) != addr:
                    raise ValueError('%s: base XDF does not point to stock location' % src)
            else:
                addr = lay[(nm, stage)] - XDF_BASE
            title = 'MS_S%d_%s' % (stage, short)
            desc = '[MAP SWITCH %s] %s%s.' % (sname, func, ' = stock' if stage == 0 else '')
            blocks.append(emit_map(xml, src, addr, title, cat, desc, newid()))
            if verbose:
                print('  %-20s %-18s @%04X' % (sname, title, addr))
    blocks.append(CONST % (newid(), 'MS_release',
                           'Map Switch release flashed in THIS bin (1 = R1, 2 = R2 ...). Read-only info, '
                           'written by the patch tool. 65535 = bin not patched.',
                           CAT_SETUP, b.STAMP_FILE + 4 - XDF_BASE, 16, '', 'X'))

    xml = mark_switched(xml)
    cat_re = re.compile(r'    <CATEGORY index="0x[0-9A-Fa-f]+" name="[^"]*"\s*/>\n')
    last = list(cat_re.finditer(xml))[-1]
    cats = ''.join('    <CATEGORY index="0x%X" name="MAP SWITCH - %s" />\n' % (idx, sname)
                   for _s, idx, _c, _st, sname in SLOTS)
    cats += '    <CATEGORY index="0x%X" name="MAP SWITCH - Setup" />\n' % CAT_SETUP_IDX
    xml = xml[:last.end()] + cats + xml[last.end():]
    xml = re.sub(r'<deftitle>([^<]*)</deftitle>',
                 lambda m: '<deftitle>%s Map Switch %s</deftitle>' % (m.group(1), version.TAG), xml, count=1)
    xml = re.sub(r'(<XDFHEADER>.*?<description>)',
                 lambda m: m.group(1) + 'Map Switch %s (%s). ' % (version.TAG, version.DATE),
                 xml, count=1, flags=re.S)
    return xml.replace('</XDFFORMAT>', ''.join(blocks) + '</XDFFORMAT>')


def main():
    pos = [a for a in sys.argv[1:] if not a.startswith('--')]
    if len(pos) != 2:
        print(__doc__)
        sys.exit(1)
    xml = open(pos[0], encoding='utf-8', errors='replace').read()
    out = build_xdf(xml, verbose=True)
    open(pos[1], 'w', encoding='utf-8').write(out)
    print('--- written:', pos[1])


if __name__ == '__main__':
    main()
