#!/usr/bin/env python3
"""
Membuat daftar kata (satu kata per baris, huruf a-z saja) dari ITIS, ChEBI, dan PubChem
untuk diunggah ke Eksplor Kata Baru (panel Sumber Kata).

Cara pakai (butuh Python 3.8+, tanpa pustaka tambahan, koneksi internet yang cukup cepat):
    python buat-daftar-kata.py                 -> ketiganya
    python buat-daftar-kata.py itis chebi      -> hanya yang disebut

Hasil: itis.txt, chebi.txt, pubchem.txt di folder yang sama dengan skrip ini.

Ukuran unduhan (dibaca langsung, tidak disimpan penuh, kecuali ITIS yang disimpan sementara):
    ChEBI    ~9 MB
    ITIS     ~225 MB (disimpan sementara, dihapus setelah selesai)
    PubChem  ~1,9 GB (dibaca sambil diunduh, bisa puluhan menit)

Aturan kata (disamakan dengan penyaring game di situs): huruf a-z saja, panjang 3 sampai 15,
tanpa kata yang sudah ada di words.txt kamusmu (supaya file tidak membengkak).
PubChem hanya menyimpan kata yang muncul minimal 2 kali, karena banyak nama senyawa
hanya potongan sistematis yang muncul sekali dan hampir pasti bukan kata game.

Opsi: --words PATH   lokasi words.txt untuk dibuang dari hasil (otomatis dicari di ../wordhelper/words.txt)
      --pubchem-min N  minimal kemunculan kata PubChem (bawaan 2)
      --local-itis PATH / --local-chebi PATH / --local-pubchem PATH   pakai file yang sudah diunduh sendiri
"""
import argparse, gzip, io, os, re, sqlite3, sys, tempfile, unicodedata, urllib.request, zipfile
from collections import Counter

URL = {
    'itis': 'https://www.itis.gov/downloads/itisSqlite.zip',
    'chebi': 'https://ftp.ebi.ac.uk/pub/databases/chebi/flat_files/names.tsv.gz',
    'pubchem': 'https://ftp.ncbi.nlm.nih.gov/pubchem/Compound/Extras/CID-Title.gz',
}
HERE = os.path.dirname(os.path.abspath(__file__))
WORD = re.compile(r'[A-Za-zÀ-ɏ]+')


def fold(s):
    return unicodedata.normalize('NFD', s).encode('ascii', 'ignore').decode().lower()


def tokens(text):
    for m in WORD.finditer(text):
        w = fold(m.group())
        if 3 <= len(w) <= 15 and w.isalpha():
            yield w


def opener(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'daftar-kata/1.0'})
    return urllib.request.urlopen(req, timeout=120)


def lines_gz(path_or_url):
    raw = opener(path_or_url) if path_or_url.startswith('http') else open(path_or_url, 'rb')
    with gzip.GzipFile(fileobj=raw) as g:
        for b in io.TextIOWrapper(g, encoding='utf-8', errors='replace', newline=''):
            yield b.rstrip('\r\n')


def build_itis(src):
    tmp = tempfile.mkdtemp(prefix='itis_')
    zp = src if src else os.path.join(tmp, 'itis.zip')
    if not src:
        print('ITIS: mengunduh (~225 MB)...', flush=True)
        with opener(URL['itis']) as r, open(zp, 'wb') as f:
            done = 0
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b); done += len(b)
                print(f'\r  {done / 1e6:.0f} MB', end='', flush=True)
            print()
    with zipfile.ZipFile(zp) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(('.sqlite', '.sqlite3', '.db')))
        z.extract(name, tmp); db = os.path.join(tmp, name)
    con = sqlite3.connect(db)
    cols = [r[1] for r in con.execute('PRAGMA table_info(taxonomic_units)')]
    use = [c for c in ('unit_name1', 'unit_name2', 'unit_name3', 'unit_name4', 'complete_name') if c in cols]
    if not use:
        sys.exit('ITIS: tabel taxonomic_units tidak punya kolom nama yang dikenal: ' + ', '.join(cols))
    out = set()
    for row in con.execute(f"SELECT {', '.join(use)} FROM taxonomic_units"):
        for v in row:
            if v:
                out.update(tokens(str(v)))
    con.close()
    return out


def build_chebi(src):
    print('ChEBI: membaca names.tsv.gz...', flush=True)
    it = lines_gz(src or URL['chebi'])
    head = next(it).split('\t')
    idx = next((i for i, h in enumerate(head) if h.strip().lower() == 'name'), None)
    out = set()
    for ln in it:
        f = ln.split('\t')
        if idx is not None and idx < len(f):
            out.update(tokens(f[idx]))
        else:
            for v in f:
                out.update(tokens(v))
    return out


def build_pubchem(src, minc):
    print('PubChem: membaca CID-Title.gz (besar, sabar)...', flush=True)
    cnt = Counter(); n = 0
    for ln in lines_gz(src or URL['pubchem']):
        t = ln.split('\t', 1)
        if len(t) == 2:
            cnt.update(set(tokens(t[1])))
        n += 1
        if n % 2000000 == 0:
            print(f'  {n / 1e6:.0f} juta baris, {len(cnt):,} kata unik', flush=True)
    return {w for w, c in cnt.items() if c >= minc}


def load_words(path):
    if not path or not os.path.exists(path):
        return set()
    with open(path, encoding='utf-8', errors='replace') as f:
        return {x.strip().lower() for x in f if x.strip()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('which', nargs='*', default=['itis', 'chebi', 'pubchem'])
    ap.add_argument('--words', default=None)
    ap.add_argument('--pubchem-min', type=int, default=2)
    ap.add_argument('--local-itis'); ap.add_argument('--local-chebi'); ap.add_argument('--local-pubchem')
    ap.add_argument('--out', default=HERE)
    a = ap.parse_args()
    wp = a.words or next((p for p in (os.path.join(HERE, '..', 'wordhelper', 'words.txt'), os.path.join(HERE, 'words.txt')) if os.path.exists(p)), None)
    known = load_words(wp)
    print(f'Kamus untuk dibuang dari hasil: {len(known):,} kata' + (f' ({wp})' if wp else ' (tidak ditemukan)'))
    for name in a.which:
        if name == 'itis': res = build_itis(a.local_itis)
        elif name == 'chebi': res = build_chebi(a.local_chebi)
        elif name == 'pubchem': res = build_pubchem(a.local_pubchem, a.pubchem_min)
        else:
            print('lewati:', name); continue
        res = sorted(res - known)
        p = os.path.join(a.out, name + '.txt')
        with open(p, 'w', encoding='utf-8', newline='\n') as f:
            f.write('\n'.join(res) + '\n')
        print(f'{name}: {len(res):,} kata baru -> {p}')


if __name__ == '__main__':
    main()
