"""Reproduce the three archived isolated wave studies from exact text inputs.

No network, database, model or GitHub write. Run in a disposable authorized cloud
workspace. Original scripts and recorded results are never modified. The recovery
script's archive-loading preamble alone is adapted to the source-file layout;
we verify the files rather than claiming to have the original nested ZIP bytes.
"""
from pathlib import Path
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
EXPECTED = {
    'wave-budget/test_wave_budget.py': '0b27e5e4083d238901619dcfe700b72dd08caf25366fa0c16cfe5f322f13dcd2',
    'wave-budget/preimage/src/agent_memory/retrieval/evidence_research.py': 'f9850252b0f40752abb8cfcdd121dae9b364ce8550d8de75fe1028687637901e',
    'wave-budget/preimage/src/agent_memory/retrieval/evidence_research_contracts.py': '6adb557946f0a2f40ce345a2c634c25571eba20e227ffaa442b9bc069b8a3d79',
    'wave-budget/postimage/src/agent_memory/retrieval/evidence_research.py': 'bd1b6dc2c8cede6a988be89cefc790b9800272c24273a59e42442d44cdc39a07',
    'wave-admission/probe.py': '8dd5b72a8f6c91e663cd61807c32425872e5f8ddafe40e2695087d6a54b223bd',
    'wave-admission/postimage.py': '1d2a9e05e5b52bd1ace8f5f473cc1fc7dc6c8bfb90370278f6b1860462e0dd67',
    'wave-admission/wave_admission.patch': 'dbc59b777358822b227163469b68313a877db5e249a80313be83724e28400bf4',
    'wave-admission/result.json': 'b6a4d1d3368267bedd588f2d50e47546d9a192165516f5168c5b55dc02d7e05b',
    'wave-recovery/build_and_test.py': '3711013bd5edeb8fe6c799db4b8361a8ce0f3250b0c65c201e648697189b72f6',
    'wave-recovery/postimage.py': '8fc6e21237340dbdf763e0035eb8b379be3ad1b376d284394a5d41c1d705484b',
    'wave-recovery/wave_recovery.patch': 'aee68c65e601f9fd034ebac0ed4c3ac963d0d9b1c62ad55f8ba781bc8ad2b571',
    'wave-recovery/result.json': 'b8f91a60200a35535dce2c1be2f9f6318de78a3b86161cfd45d44a826561e8ed',
}

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

for name, digest in EXPECTED.items():
    if sha(ROOT / name) != digest:
        raise RuntimeError('archived source mismatch: ' + name)

with tempfile.TemporaryDirectory() as td:
    temp = Path(td)
    orig = temp / 'original'
    shutil.copytree(ROOT / 'wave-budget', orig)
    subprocess.run([sys.executable, str(orig / 'test_wave_budget.py')], check=True)
    admit = temp / 'admission'
    subprocess.run([sys.executable, str(ROOT / 'wave-admission/probe.py'), str(orig), str(admit)], check=True)
    for name in ('wave_admission.patch', 'postimage.py', 'result.json'):
        if sha(admit / name) != sha(ROOT / 'wave-admission' / name):
            raise RuntimeError('admission result drift: ' + name)
    recover = temp / 'recovery'
    recover.mkdir()
    # The original recovery script records the upstream archive digest. Here a
    # new text-only input container is built, not the original admission ZIP.
    # Its digest will differ and is explicitly excluded from result comparison.
    source = (ROOT / 'wave-recovery/build_and_test.py').read_text()
    start = source.index('    with zipfile.ZipFile(UPSTREAM) as z:')
    end = source.index("    sys.path.insert(0,str(work/'original'))", start)
    source = source[:start] + (
        '    prior=(Path(sys.argv[1])/"postimage.py").read_bytes()\n'
        '    assert sha(prior)==EXPECTED_SHA\n'
        '    shutil.copytree(Path(sys.argv[2]),work/"original")\n'
    ) + source[end:]
    upstream = recover / 'inputs' / 'wave_admission.zip'
    upstream.parent.mkdir()
    with zipfile.ZipFile(upstream, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        for f in sorted(admit.iterdir()):
            z.write(f, f.name)
    script = recover / 'reproduce_from_text.py'
    script.write_text(source)
    subprocess.run([sys.executable, str(script), str(admit), str(orig)], check=True)
    for name in ('wave_recovery.patch', 'postimage.py'):
        if sha(recover / name) != sha(ROOT / 'wave-recovery' / name):
            raise RuntimeError('recovery source drift: ' + name)
    actual = json.loads((recover / 'result.json').read_text())
    historical = json.loads((ROOT / 'wave-recovery/result.json').read_text())
    for item in (actual, historical):
        item.pop('upstream_archive_sha256')
    if actual != historical:
        raise RuntimeError('recovery case metrics drift')
    print('Archived source verification and all isolated wave results matched (excluding newly packed upstream ZIP identity).')
