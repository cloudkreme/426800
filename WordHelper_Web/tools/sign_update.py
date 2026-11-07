r"""Buat update.json (bridge.py bertanda tangan) untuk dikirim otomatis ke Bridge teman.

Cara pakai:
  1. Naikkan angka BRIDGE_VERSION di Bridge\426800-Bridge\bridge.py (mis. 1 -> 2) setelah mengubah kodenya.
  2. python tools\sign_update.py
  3. Unggah update.json (hasilnya di folder WordHelper_Web) lewat situs: Lainnya -> Akun & Perangkat -> Update Bridge.
Kunci privat (tools\update_private.key) dibuat otomatis pertama kali. JANGAN dibagikan dan jangan di-commit; simpan cadangannya.
Kalau kunci hilang / diganti, Bridge yang sudah terpasang tidak bisa diperbarui lagi (harus unduh ulang zip)."""
import base64, json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import ed25519_pure as ed

HERE = Path(__file__).parent
ROOT = HERE.parent
KEY = HERE / "update_private.key"
SRC = ROOT / "Bridge" / "426800-Bridge" / "bridge.py"
OUT = ROOT / "update.json"

if not KEY.exists():
    import os
    KEY.write_text(os.urandom(32).hex())
    print("Kunci baru dibuat:", KEY)
seed = bytes.fromhex(KEY.read_text().strip())
pub = base64.b64encode(ed.public_key(seed)).decode()

code = SRC.read_bytes()
m = re.search(rb"^BRIDGE_VERSION\s*=\s*(\d+)\s*$", code, re.M)
if not m:
    sys.exit("BRIDGE_VERSION tidak ditemukan di bridge.py")
ver = int(m.group(1))
pk = re.search(rb'^UPDATE_PUBKEY\s*=\s*"([^"]*)"', code, re.M)
if not pk or pk.group(1).decode() != pub:
    sys.exit("UPDATE_PUBKEY di bridge.py tidak cocok dengan kunci ini.\nKunci publik seharusnya: " + pub)
try:
    compile(code, "bridge.py", "exec")
except SyntaxError as e:
    sys.exit("bridge.py punya kesalahan sintaks: %s" % e)

sig = ed.sign(seed, b"426800-bridge-update|%d|" % ver + code)
OUT.write_text(json.dumps({"version": ver, "code": base64.b64encode(code).decode(), "sig": base64.b64encode(sig).decode()}))
print("Selesai: %s (versi %d, %d byte). Unggah file ini di situs." % (OUT, ver, len(code)))
print("Kunci publik:", pub)
