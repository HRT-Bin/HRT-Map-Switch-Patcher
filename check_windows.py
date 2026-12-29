"""Compare the packaged Windows app with the source on temporary synthetic inputs."""
import hashlib
from pathlib import Path
import random
import subprocess
import sys
import tempfile

import engines
import version


def fixture(key):
    builder = engines.get(key)._bx
    data = bytearray([255]) * 524288
    rng = random.Random(13)

    def put(offset, value):
        data[offset:offset + len(value)] = value

    def fill(offset, size):
        put(offset, rng.randbytes(size))

    if key == 'ms42':
        put(0, builder.RESET_VEC)
        put(builder.SITE_TASK, builder.ORIG_TASK)
        put(builder.SITE_RPM, builder.ORIG_RPM)
        for _, site, address, interp, size in builder.MAPS:
            put(site, bytes.fromhex('e6fc') + builder.u16(address)
                + bytes([0xDA, builder.INTERP_SEG]) + builder.u16(builder.INTERP[interp]))
            fill(builder.stock_file(address), size)
    elif key == 'ms430069':
        for site, value in builder.ORIG.items():
            put(site, value)
        for offset, size in builder.SRC.values():
            fill(builder.CAL + offset, size)
        for name, offset, _, _, size, site, _, _ in builder.TYPEB:
            put(site, bytes.fromhex(builder._TYPEB_ORIG[name]))
            fill(builder.CAL + offset, size)
        for _, offset, bits, sites, _, _ in builder.CONSTS:
            for site in sites:
                put(site + 2, builder.u16(offset))
            fill(builder.CAL + offset, bits // 8)
    else:
        put(builder.SITE_EFE7, bytes.fromhex('f7f8e7ef'))
        put(builder.SITE_CAN, bytes.fromhex('f2fce4e0'))
        for _, offset, page, size, sites in builder.MAPS:
            for site in sites:
                put(site, builder._hook_orig(offset, page))
            fill(page * 0x4000 + offset, size)
        for _, offset, _, sites in builder.CONSTS:
            for site in sites:
                put(site + 2, builder.u16(offset))
            fill(builder.CAL + offset, 1)
    return bytes(data)


def check(executable):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        rows = []
        for name, keys in [('ms42', ['ms42']), ('ms430069', ['ms430069']),
                           ('X', ['ms43x', 'ms43xlive'])]:
            raw = fixture(keys[-1])  # Both MS43X variants share the Live test input.
            (folder / (name + '.bin')).write_bytes(raw)
            for key in keys:
                engine = engines.get(key)
                patched, _ = engine.patch(raw)
                xml = engine.xdf().replace('\n', '\r\n').encode('utf-8')
                rows.append(f'{name}_{key.upper()}_{version.TAG} '
                            f'{hashlib.sha256(patched).hexdigest()} '
                            f'{hashlib.sha256(xml).hexdigest()}')
        (folder / 'checks.txt').write_text('\n'.join(rows), encoding='utf-8')
        result = subprocess.run([executable, '--self-test'], cwd=tmp, timeout=180)
        report = (folder / 'self-test.log').read_text(encoding='utf-8')
        print(report)
        result.check_returncode()
        if report.count(' PASS ') != 4:
            raise RuntimeError('Incomplete release check')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('Usage: python check_windows.py path/to/MapSwitch_Patcher.exe')
    check(Path(sys.argv[1]).resolve(strict=True))
