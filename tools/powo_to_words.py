"""
Ubah berkas WCVP/POWO (wcvp_names.csv + wcvp_distribution.csv) menjadi daftar kata kecil
(satu kata per baris: nama genus dan nama spesies/epitet) untuk menu "Eksplor Kata Baru".

Contoh (Windows, dari folder ini):
    python powo_to_words.py --names C:\\Users\\frant\\Downloads\\wcvp\\wcvp_names.csv ^
                            --dist  C:\\Users\\frant\\Downloads\\wcvp\\wcvp_distribution.csv ^
                            --out   C:\\Users\\frant\\Downloads\\wcvp\\wcvp_indonesia_words.txt

Pilihan:
    --scope indonesia   hanya takson yang tercatat di wilayah Indonesia (bawaan)
    --scope world       semua takson di dunia
    --native-only       (indonesia) abaikan catatan "introduced" / "extinct" / "doubtful"
    --synonyms          ikutkan sinonim (bawaan: hanya nama diterima / Accepted)
    --infra             ikutkan epitet subspesies / varietas / forma
    --variants          tambahkan ejaan "-ii" untuk epitet berakhiran "-i" (WCVP "arnoldi" -> juga "arnoldii");
                        sebagian varian itu tidak ada di game, jadi cek dulu lewat tombol "Salin untuk bot"

Wilayah Indonesia pada data WCVP (kode TDWG level 3): SUM Sumatera, JAW Jawa, BOR Borneo,
SUL Sulawesi, MOL Maluku, LSI Nusa Tenggara (Lesser Sunda), NWG New Guinea.
Catatan: BOR dan NWG juga mencakup bagian di luar Indonesia (Malaysia, Brunei, Papua Nugini).
"""
import argparse
import csv
import re
import sys
import unicodedata
from pathlib import Path

IDN = {"SUM", "JAW", "BOR", "SUL", "MOL", "LSI", "NWG"}
csv.field_size_limit(10 ** 8)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().strip()
    return s if re.fullmatch(r"[a-z]{2,}", s) else ""


def rows(path: Path):
    with path.open("r", encoding="utf-8", newline="") as f:
        r = csv.reader(f, delimiter="|", quoting=csv.QUOTE_NONE)
        head = next(r)
        idx = {h: i for i, h in enumerate(head)}
        for row in r:
            yield idx, row


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--names", required=True, type=Path)
    ap.add_argument("--dist", type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--scope", choices=["indonesia", "world"], default="indonesia")
    ap.add_argument("--native-only", action="store_true")
    ap.add_argument("--synonyms", action="store_true")
    ap.add_argument("--infra", action="store_true")
    ap.add_argument("--variants", action="store_true")
    a = ap.parse_args()

    in_idn = None
    if a.scope == "indonesia":
        if not a.dist:
            sys.exit("--dist wajib untuk --scope indonesia")
        in_idn = set()
        n = 0
        for idx, row in rows(a.dist):
            n += 1
            if row[idx["area_code_l3"]] not in IDN:
                continue
            if a.native_only and (row[idx["introduced"]] == "1" or row[idx["extinct"]] == "1" or row[idx["location_doubtful"]] == "1"):
                continue
            in_idn.add(row[idx["plant_name_id"]])
        print(f"distribusi: {n:,} baris, {len(in_idn):,} nama tercatat di Indonesia", file=sys.stderr)

    ranks = {"Species"} | ({"Subspecies", "Variety", "Form", "Subvariety"} if a.infra else set())
    genera, epithets = set(), set()
    seen = used = 0
    for idx, row in rows(a.names):
        seen += 1
        if row[idx["taxon_rank"]] not in ranks:
            continue
        if not a.synonyms and row[idx["taxon_status"]] != "Accepted":
            continue
        if in_idn is not None:                                   # sinonim ikut bila nama diterimanya tercatat di Indonesia
            pid = row[idx["plant_name_id"]]
            acc = row[idx["accepted_plant_name_id"]] or pid
            if pid not in in_idn and acc not in in_idn:
                continue
        used += 1
        g = norm(row[idx["genus"]])
        if g:
            genera.add(g)
        for col in ("species", "infraspecies"):
            e = norm(row[idx[col]]) if col in idx and row[idx[col]] else ""
            if e:
                epithets.add(e)
    if a.variants:                                               # WCVP menulis "arnoldi"; banyak sumber lain (dan game) "arnoldii"
        epithets |= {e + "i" for e in epithets if e.endswith("i") and not e.endswith("ii")}
    words = sorted(genera | epithets)
    a.out.write_text("\n".join(words) + "\n", encoding="utf-8")
    print(f"nama dibaca: {seen:,} | dipakai: {used:,} | genus unik: {len(genera):,} | epitet unik: {len(epithets):,}", file=sys.stderr)
    print(f"kata unik: {len(words):,} -> {a.out} ({a.out.stat().st_size / 1e6:.2f} MB)", file=sys.stderr)


if __name__ == "__main__":
    main()
