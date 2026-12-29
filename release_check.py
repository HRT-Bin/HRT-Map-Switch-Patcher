"""Run the packaged Tk callbacks on deterministic test data in a temporary directory."""
import hashlib
import tempfile
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path
from tkinter import messagebox

import engines
import version


def check(app):
    # The test runner supplies synthetic inputs and reference SHA-256 values.
    manifest = Path('checks.txt')
    if not manifest.is_file():
        return 2
    with open('self-test.log', 'x', encoding='utf-8') as log:
        try:
            cases = [line.split() for line in manifest.read_text('utf-8-sig').splitlines()]
            expected = {f'{name}_{key.upper()}_{version.TAG}': (name, key)
                        for name, key in [('ms42', 'ms42'), ('ms430069', 'ms430069'),
                                          ('X', 'ms43x'), ('X', 'ms43xlive')]}
            if len(cases) != 4 or {c[0] for c in cases} != set(expected):
                raise ValueError('Invalid test manifest')
            messages = []
            messagebox.showinfo = lambda title, msg: messages.append(title)
            messagebox.showwarning = messagebox.showerror = lambda title, msg: messages.append(msg)
            with tempfile.TemporaryDirectory() as folder:
                for stem, bin_hash, xdf_hash in cases:
                    name, key = expected[stem]
                    src = Path(folder, name + '.bin')
                    src.write_bytes(Path(name + '.bin').read_bytes())
                    app.load_bin(str(src))
                    if key.startswith('ms43x'):
                        options = {str(w.cget('value')): w for w in app.varbox.winfo_children()}
                        options[key].invoke()
                    if app.engine is not engines.get(key) or app.btn.instate(['disabled']):
                        raise ValueError('Detection or selection failed for ' + key)
                    messages.clear()
                    app.btn.invoke()
                    if messages != ['Done']:
                        raise RuntimeError(str(messages))
                    out = Path(folder, stem + '_MAPSWITCH.bin').read_bytes()
                    xdf = Path(folder, stem + '.xdf').read_bytes()
                    ET.fromstring(xdf.decode('utf-8'))
                    if len(out) != 524288 or engines.detect_patched(out) != (app.engine, version.TAG):
                        raise ValueError('Unexpected patch for ' + key)
                    for data, digest in [(out, bin_hash), (xdf, xdf_hash)]:
                        if hashlib.sha256(data).hexdigest() != digest:
                            raise ValueError('Output mismatch for ' + key)
                    app.load_bin(str(Path(folder, stem + '_MAPSWITCH.bin')))
                    if not app.btn.instate(['disabled']):
                        raise ValueError('Double patch available')
                    print(stem, 'PASS', len(out), len(xdf), bin_hash, xdf_hash, file=log, flush=True)
        except Exception:
            traceback.print_exc(file=log)
            return 1
    return 0
