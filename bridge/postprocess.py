"""
Post-processing jejak ketikan OCR -> kata final (baik dari kamus maupun di luar kamus).

Fitur utama:
- Memuat kamus `words.txt` yang sama persis dengan website 426800 (tidak mencampur daftar kandidat luar).
- Memahami aturan sambung kata: kata baru harus diawali akhiran (1-4 huruf) dari kata sebelumnya
  (kecuali sesudah timeout/match baru).
- Tahan terhadap pemain *freestyle* (spam huruf acak panjang berkali-kali -> hapus -> baru ketik
  kata asli seperti `a -> aslkkskddf -> a -> adknfnksnmk -> a -> ayam`):
  * Tidak memecah di tengah spam freestyle.
  * Voting konsensus memutus cabang hapus/freestyle sehingga kata akhir (`ayam`) selalu menang.
  * Jika freestyle gagal/timeout tanpa jawaban diterima, ketikan acak tidak disimpan sebagai `LUAR KAMUS`.
- Deteksi & penolakan jawaban salah / batal (`ss -> ssr -> ss`, `ip -> ipu -> ip -> ipk`).
- Anti false-positive pada awalan diam 1-langkah (`ts`, `kk`, `sis`).
- Pemecah pengaman (multi-turn splitter) bila 2 giliran sah sempat menyatu (`ampun -> punah`, `gila -> ilam`).
"""
from __future__ import annotations

from bisect import bisect_left
import re
from dataclasses import dataclass
from pathlib import Path

_CONSONANT_RUN_RE = re.compile(r"[^aeiouy]{5,}")


class WordDictionary:
    """Memuat daftar kata referensi yang sama dengan kamus website (words.txt)."""

    def __init__(self):
        self.words: set[str] = set()
        self.sorted_words: list[str] = []
        self._by_prefix3: dict[str, list[str]] = {}
        self.loaded_sources: list[Path] = []
        self.is_fallback: bool = False

    def add_words(self, words: list[str] | set[str]):
        for raw in words:
            w = raw.strip().lower()
            if 2 <= len(w) <= 32 and w.isalpha() and w.isascii():
                self.words.add(w)
        self._rebuild_index()

    def _rebuild_index(self):
        self.sorted_words = sorted(self.words)
        idx: dict[str, list[str]] = {}
        for w in self.sorted_words:
            if len(w) >= 3:
                idx.setdefault(w[:3], []).append(w)
        self._by_prefix3 = idx

    def _load_files(self, paths: list[Path]) -> int:
        seen_files: set[Path] = set()
        self.loaded_sources = []
        for path in paths:
            try:
                rp = path.resolve()
            except Exception:
                continue
            if rp in seen_files or not rp.is_file():
                continue
            seen_files.add(rp)
            try:
                with rp.open("r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        w = line.strip().lower()
                        if 2 <= len(w) <= 32 and w.isalpha() and w.isascii():
                            self.words.add(w)
                self.loaded_sources.append(rp)
            except Exception:
                continue
        self._rebuild_index()
        return len(self.words)

    def load_default(self, repo_root: Path, here: Path, extra_paths: list[Path] | None = None) -> int:
        """
        Cari dan muat `words.txt` (kamus utama website 426800) secara eksklusif agar status
        `kamus` vs `LUAR KAMUS` 100% sama dengan website.
        """
        self.words.clear()
        self.loaded_sources = []
        self.is_fallback = False

        if extra_paths:
            existing = [p for p in extra_paths if p.is_file()]
            if existing:
                return self._load_files(existing)

        direct_candidates: list[Path] = [
            here / "words.txt",
            repo_root / "site" / "words.txt",
            repo_root / "words.txt",
            repo_root / "wordhelper" / "words.txt",
        ]

        home_parent = Path.home().parent.resolve()
        cur = repo_root.resolve()
        for _ in range(5):
            parent = cur.parent
            if parent == cur or parent == home_parent:
                break
            direct_candidates.append(parent / "words.txt")
            direct_candidates.append(parent / "site" / "words.txt")
            cur = parent

        for p in direct_candidates:
            if p.is_file() and p.stat().st_size > 0:
                files = [p]
                custom = p.parent / "custom_words.txt"
                if custom.is_file() and custom.stat().st_size > 0:
                    files.append(custom)
                return self._load_files(files)

        sumber = repo_root / "sumber-kata"
        if sumber.is_dir():
            files = [p for p in sorted(sumber.glob("*.txt")) if p.stat().st_size > 0]
            if files:
                self.is_fallback = True
                return self._load_files(files)

        return 0

    def __contains__(self, word: str) -> bool:
        return word in self.words

    def find_completions(self, stem: str, end_suffix: str, max_extra: int = 3) -> list[str]:
        """Cari kata kamus yang diawali `stem`, diakhiri `end_suffix`, dan tambahannya 1..max_extra huruf."""
        if len(stem) < 3 or not self.words:
            return []
        bucket = self._by_prefix3.get(stem[:3], ())
        if not bucket:
            return []
        min_len = len(stem) + 1
        max_len = len(stem) + max_extra
        out = [
            w
            for w in bucket
            if min_len <= len(w) <= max_len
            and w.startswith(stem)
            and (not end_suffix or w.endswith(end_suffix))
        ]
        out.sort(key=lambda w: (len(w), w))
        return out

    def find_near_matches(self, word: str, start_prefix: str, end_suffix: str) -> list[str]:
        """Cari kata kamus dengan panjang sama & beda tepat 1 huruf (untuk memperbaiki 1 salah baca OCR)."""
        if len(word) < 3 or not self.words:
            return []
        target_len = len(word)
        bucket = self._by_prefix3.get(word[:3], ())
        if not bucket:
            return []
        cands: list[str] = []
        for w in bucket:
            if len(w) != target_len:
                continue
            if start_prefix and not w.startswith(start_prefix):
                continue
            if end_suffix and not w.endswith(end_suffix):
                continue
            if sum(1 for a, b in zip(w, word) if a != b) == 1:
                cands.append(w)
        return cands

    def find_bridge_candidates(
        self,
        start_prefix: str,
        end_suffix: str,
        used_words: set[str] | None = None,
        max_results: int = 25,
    ) -> list[str]:
        """
        Meniru logika `infRun(prev, v)` milik website/Bridge 426800:
        cari semua kata kamus yang belum terpakai, diawali `start_prefix`, dan diakhiri `end_suffix`.
        Mengembalikan hingga `max_results + 1` kandidat (cepat via binary search `bisect_left`).
        """
        if not start_prefix or not end_suffix or not self.sorted_words:
            return []
        out: list[str] = []
        i = bisect_left(self.sorted_words, start_prefix)
        n = len(self.sorted_words)
        while i < n:
            w = self.sorted_words[i]
            if not w.startswith(start_prefix):
                break
            if len(w) > len(start_prefix) and w != start_prefix and w.endswith(end_suffix):
                if not used_words or w not in used_words:
                    out.append(w)
                    if len(out) > max_results:
                        break
            i += 1
        return out


@dataclass
class StepRead:
    text: str
    conf: float
    min_conf: float
    duration_ms: float
    last_raw_idx: int = -1


@dataclass
class TurnResult:
    word: str
    trajectory: list[str]
    start_prefix: str
    next_prefix: str
    in_dictionary: bool
    end_matched: bool
    reconstructed: bool
    note: str = ""


def _hamming(a: str, b: str) -> int:
    return sum(1 for x, y in zip(a, b) if x != y)


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if ca == cb else 1)))
        prev = cur
    return prev[-1]


def _looks_like_freestyle_gibberish(word: str) -> bool:
    """
    Deteksi ketikan acak/keymash freestyle (mis. `aslkkskddf`, `adknfnksnmk`, `alsknfdkjsdfkjnb`)
    agar tidak disangka kata asli luar kamus bila pemain kehabisan waktu saat freestyle.
    Aman terhadap kata nyata berkonsonan rapat seperti `angklung`, `kompleks`, `struktur`, `transkripsi`.
    """
    if len(word) < 4:
        return False
    vowels = sum(1 for ch in word if ch in "aeiouy")
    # Izinkan singkatan/akronim 4-6 huruf tanpa vokal (mis. kpknl, mdbs, bsnp, wpgmc)
    if len(word) >= 7 and vowels == 0:
        return True
    if len(word) >= 7 and _CONSONANT_RUN_RE.search(word):
        return True
    if len(word) >= 7 and (vowels / len(word)) < 0.12:
        return True
    return False


def _ended_mid_freestyle_erase(steps: list[StepRead], start_prefix: str, candidate: str) -> bool:
    """
    Di game ini penghapusan TIDAK bisa bulk (selalu bertahap per huruf: `asdf -> asd -> as -> a`).
    Bila pemain sedang menghapus ketikan acak freestyle secara bertahap lalu kehabisan waktu
    tepat di sisa pendek yang kebetulan ada di kamus (mis. `aslkkskddf -> ... -> aslk -> asl -> as`)
    dan ujungnya tidak dikonfirmasi oleh `next_prefix`, deteksi & tolak agar tidak dianggap kata sah.
    """
    if len(steps) < 3 or len(candidate) > len(start_prefix) + 2:
        return False
    shrink_count = 0
    peak_idx = len(steps) - 1
    i = len(steps) - 1
    while i > 0:
        cur_t = steps[i].text
        prv_t = steps[i - 1].text
        if len(prv_t) > len(cur_t) and prv_t.startswith(cur_t):
            shrink_count += 1
            peak_idx = i - 1
            i -= 1
        else:
            break
    if shrink_count < 2:
        return False
    peak_w = steps[peak_idx].text
    return len(peak_w) >= len(candidate) + 3 and _looks_like_freestyle_gibberish(peak_w)


def _merge_raw_steps(
    raw_steps: list[StepRead],
    dictionary: WordDictionary,
    start_prefix: str,
    next_prefix: str,
    min_conf: float = 0.12,
) -> list[StepRead]:
    merged: list[StepRead] = []
    for raw_i, st in enumerate(raw_steps):
        idx_val = st.last_raw_idx if st.last_raw_idx >= 0 else raw_i
        txt = st.text.lower().strip()
        if not txt or st.conf < min_conf:
            continue
        if len(txt) >= 6 and _looks_like_freestyle_gibberish(txt) and txt not in dictionary:
            corroborated = start_prefix and next_prefix and txt.startswith(start_prefix) and txt.endswith(next_prefix)
            if not corroborated:
                continue
        if merged and merged[-1].text == txt:
            merged[-1].duration_ms += st.duration_ms
            merged[-1].last_raw_idx = max(merged[-1].last_raw_idx, idx_val)
            if st.conf > merged[-1].conf:
                merged[-1].conf = st.conf
                merged[-1].min_conf = st.min_conf
        else:
            merged.append(StepRead(txt, st.conf, st.min_conf, st.duration_ms, last_raw_idx=idx_val))
    return merged


def _matching_prev_suffixes(prev_word: str, word: str) -> list[str]:
    """Daftar akhiran `prev_word` (panjang 4..1) yang menjadi awalan ketat dari `word`."""
    if not prev_word or not word:
        return []
    max_k = min(4, len(prev_word), len(word) - 1)
    if max_k < 1:
        return []
    out: list[str] = []
    for k in range(max_k, 0, -1):
        suf = prev_word[-k:]
        if word.startswith(suf):
            out.append(suf)
    return out


def _is_exact_prev_suffix(prev_word: str, text: str) -> bool:
    """True bila `text` sendiri adalah akhiran (1..4 huruf) dari `prev_word` (baru awalan, belum diketik)."""
    if not prev_word or not text or len(text) > min(4, len(prev_word)):
        return False
    return prev_word.endswith(text)


def _infer_left_start(left_steps: list[StepRead]) -> str:
    """Cari awalan utama dari potongan kiri yang berakhir di `left_steps[-1]`."""
    w1 = left_steps[-1].text
    first_ch = w1[0]
    for st in left_steps:
        if st.text.startswith(first_ch) and w1.startswith(st.text) and len(st.text) < len(w1):
            return st.text
    return w1[:1]


def _split_merged_turns(
    steps: list[StepRead],
    dictionary: WordDictionary,
    prev_word: str = "",
) -> list[tuple[list[StepRead], str]]:
    """
    Pengaman bila 2+ giliran sambung kata sempat menyatu dalam satu paket snapshot
    (mis. `ampun -> pun -> punah`, `gila -> s -> ia -> ila -> ilam`, `hail -> il -> ilir`).
    Hanya memisah sesudah kata kamus yang sah dan TIDAK pernah memotong freestyle
    (`a -> aslkkskddf -> a -> adknfnksnmk -> a -> ayam`) maupun backspace nyata.
    """
    if len(steps) < 3:
        return [(steps, "")]

    for k in range(1, len(steps)):
        left = steps[:k]
        right = steps[k:]
        w1 = left[-1].text
        if len(w1) < 3 or w1 not in dictionary:
            continue

        left_start = _infer_left_start(left)
        left_prog = sum(1 for st in left if st.text.startswith(left_start))
        if left_prog < 2:
            continue

        # Bila di ujung kanan masih kembali mengetik kata dari awalan yang sama (meski lebih pendek dari spam
        # freestyle sebelumnya, mis. `aslkkskddf` -> `ayam`), ini MASIH giliran yang sama!
        right_last = right[-1].text
        if right_last.startswith(left_start):
            continue

        max_skip = min(2, len(right) - 1)
        matched_split: tuple[int, str] | None = None

        for skip in range(max_skip + 1):
            skipped = right[:skip]
            if any(st.text.startswith(left_start) and len(st.text) >= len(left_start) + 1 for st in skipped):
                break

            r_anchor = right[skip].text
            r_tail = right[skip:]

            if (
                1 <= len(r_anchor) <= min(4, len(w1) - 1)
                and w1.endswith(r_anchor)
                and not r_anchor.startswith(left_start)
                and not w1.startswith(r_anchor)
                and r_tail[-1].text.startswith(r_anchor)
            ):
                if not any(st.text.startswith(left_start) and len(st.text) > len(left_start) for st in r_tail[1:]):
                    matched_split = (skip, r_anchor)
                    break

            if r_anchor in dictionary and len(r_anchor) >= 3 and not r_anchor.startswith(left_start):
                sufs = _matching_prev_suffixes(w1, r_anchor)
                valid_sufs = [
                    s for s in sufs if not s.startswith(left_start) and not w1.startswith(s)
                ]
                if valid_sufs and r_tail[-1].text.startswith(valid_sufs[-1]):
                    if not any(st.text.startswith(left_start) and len(st.text) > len(left_start) for st in r_tail[1:]):
                        matched_split = (skip, valid_sufs[0])
                        break

        if matched_split is not None:
            skip, next_pref = matched_split
            rest = _split_merged_turns(right[skip:], dictionary, prev_word=w1)
            return [(left, next_pref)] + rest

    return [(steps, "")]


def _clean_trajectory(
    merged_in: list[StepRead],
    start_prefix_hint: str,
    next_prefix_hint: str,
    dictionary: WordDictionary,
    prev_word: str = "",
) -> tuple[list[StepRead], str, str]:
    merged = [StepRead(s.text, s.conf, s.min_conf, s.duration_ms, s.last_raw_idx) for s in merged_in]
    if not merged:
        return [], start_prefix_hint, next_prefix_hint

    hint = start_prefix_hint.lower().strip()
    next_prefix = next_prefix_hint.lower().strip()
    prev_w = prev_word.lower().strip()

    if hint:
        compatible = [step for step in merged if step.text.startswith(hint)]
        if not any(len(step.text) > len(hint) for step in compatible):
            # OCR can clip leading tiles. Restore only a unique dictionary word
            # corroborated by both observed prefixes and an exact visible tail.
            if next_prefix:
                tail = merged[-1].text
                completions = [hint[:size] + tail for size in range(1, len(hint) + 1)]
                matches = [word for word in completions if len(tail) >= 4
                           and word.startswith(hint) and word.endswith(next_prefix)
                           and word in dictionary]
                # Both endpoints and a growing OCR trace can establish that
                # the first glyph was confused, even for a word outside the dictionary.
                if not matches and len(hint) == 1 and len(tail) >= 6 and tail.endswith(next_prefix):
                    if any(step.conf >= .65 and len(step.text) >= 5
                           and tail.startswith(step.text) and len(step.text) == len(tail) - 1
                           for step in merged[:-1]):
                        matches = [hint + tail[1:]]
                if len(matches) == 1:
                    last = merged[-1]
                    compatible.append(StepRead(matches[0], last.conf, last.min_conf, last.duration_ms, last.last_raw_idx))
        merged = compatible

    while len(merged) >= 2:
        last = merged[-1]
        prev = merged[-2]
        if (
            len(prev.text) >= 3
            and len(last.text) <= 3
            and not last.text.startswith(prev.text[0])
            and (prev.text.endswith(last.text) or (hint and prev.text.startswith(hint) and not last.text.startswith(hint)))
        ):
            if not next_prefix:
                next_prefix = last.text
            merged.pop()
        else:
            break

    if not merged:
        return [], hint, next_prefix

    final_w = merged[-1].text
    trimmed_front = 0
    while len(merged) >= 2 and trimmed_front < 3:
        first = merged[0]
        second = merged[1]
        if first.text[0] != final_w[0]:
            merged.pop(0)
            trimmed_front += 1
            continue
        if (
            not final_w.startswith(first.text)
            and final_w.startswith(second.text)
            and (not hint or not first.text.startswith(hint) or len(first.text) > len(second.text))
        ):
            merged.pop(0)
            trimmed_front += 1
            continue
        break

    final_w = merged[-1].text
    start_prefix = hint

    if not start_prefix:
        if len(merged) == 1:
            if (
                prev_w
                and len(final_w) >= 3
                and final_w in dictionary
                and final_w != next_prefix
                and not _is_exact_prev_suffix(prev_w, final_w)
            ):
                sufs = _matching_prev_suffixes(prev_w, final_w)
                if sufs:
                    start_prefix = sufs[0]
            if not start_prefix:
                start_prefix = final_w
        else:
            if prev_w:
                sufs = _matching_prev_suffixes(prev_w, final_w)
                if sufs:
                    if merged[0].text in sufs:
                        start_prefix = merged[0].text
                    else:
                        start_prefix = sufs[0]

    if not start_prefix:
        if len(merged) >= 2 and 1 <= len(merged[0].text) <= 4 and final_w.startswith(merged[0].text) and len(final_w) > len(merged[0].text):
            start_prefix = merged[0].text
        elif len(merged) >= 2 and 1 <= len(merged[0].text) <= 4 and merged[0].text == merged[-1].text:
            start_prefix = merged[0].text
        elif len(merged) == 1:
            start_prefix = merged[0].text
        else:
            for st in merged[:4]:
                if 1 <= len(st.text) <= 4 and st.conf >= 0.35 and final_w.startswith(st.text):
                    start_prefix = st.text
                    break
            if not start_prefix:
                start_prefix = final_w[:1]

    while len(merged) >= 2:
        last = merged[-1]
        prev = merged[-2]
        if (
            start_prefix
            and len(prev.text) > len(start_prefix)
            and prev.text.startswith(start_prefix)
            and not last.text.startswith(start_prefix)
            and len(last.text) <= max(3, len(start_prefix) + 1)
        ):
            if not next_prefix:
                next_prefix = last.text
            merged.pop()
        else:
            break

    if len(merged) >= 3:
        cleaned: list[StepRead] = [merged[0]]
        for i in range(1, len(merged) - 1):
            prev = cleaned[-1]
            cur = merged[i]
            nxt = merged[i + 1]
            cur_links_to_nxt = nxt.text.startswith(cur.text) or cur.text.startswith(nxt.text)
            prev_links_to_nxt = nxt.text.startswith(prev.text) or prev.text.startswith(nxt.text)
            if (
                not cur_links_to_nxt
                and prev_links_to_nxt
                and cur.duration_ms <= 140
                and (cur.conf < max(prev.conf, nxt.conf) or (start_prefix and not cur.text.startswith(start_prefix)))
            ):
                continue
            cleaned.append(cur)
        cleaned.append(merged[-1])
        merged = cleaned

    dedup: list[StepRead] = []
    for st in merged:
        if dedup and dedup[-1].text == st.text:
            dedup[-1].duration_ms += st.duration_ms
            dedup[-1].conf = max(dedup[-1].conf, st.conf)
            dedup[-1].min_conf = max(dedup[-1].min_conf, st.min_conf)
            dedup[-1].last_raw_idx = max(dedup[-1].last_raw_idx, st.last_raw_idx)
        else:
            dedup.append(st)

    return dedup, start_prefix, next_prefix


def _consensus_final_word(steps: list[StepRead], start_prefix: str) -> str:
    """
    Voting konsensus per posisi huruf pada rantai naik terakhir (sesudah backspace / hapus freestyle terakhir).
    Menerima `steps` LENGKAP agar cabang percobaan salah / freestyle sebelumnya (`ip -> ipu -> ip -> ipk`,
    `als -> al -> ay -> aya -> ayam`) otomatis terputus dan tidak ikut memvoting kata final.
    """
    if not steps:
        return ""
    valid = [st for st in steps if not start_prefix or st.text.startswith(start_prefix)]
    if not valid:
        valid = steps

    last_idx = len(valid) - 1
    chain_start = last_idx
    while chain_start > 0:
        cur_t = valid[chain_start].text
        prv_t = valid[chain_start - 1].text
        if len(prv_t) <= len(cur_t):
            # Jangan seret sisa cabang hapus/freestyle ke rantai akhir (mis. `als -> al -> ay -> ayam`)
            if (
                not cur_t.startswith(prv_t)
                and chain_start - 2 >= 0
                and len(valid[chain_start - 2].text) > len(prv_t)
                and valid[chain_start - 2].text.startswith(prv_t)
            ):
                break
            ov = min(len(prv_t), len(cur_t))
            if _hamming(prv_t[:ov], cur_t[:ov]) <= 1:
                chain_start -= 1
                continue
        break

    chain = valid[chain_start : last_idx + 1]
    target = chain[-1].text
    if len(chain) <= 1 or len(target) < 3:
        return target

    aligned = [st for st in chain if len(st.text) <= len(target) and _hamming(st.text, target[: len(st.text)]) <= 1]
    if len(aligned) <= 1:
        return target

    chars = list(target)
    for pos in range(len(target)):
        votes: dict[str, float] = {}
        for st in aligned:
            if pos < len(st.text):
                ch = st.text[pos]
                w = st.conf * (1.0 + min(st.duration_ms, 300.0) / 600.0)
                votes[ch] = votes.get(ch, 0.0) + w
        if votes:
            chars[pos] = max(votes.items(), key=lambda kv: kv[1])[0]

    voted = "".join(chars)
    if start_prefix and not voted.startswith(start_prefix):
        return target
    return voted


def _resolve_single_segment(
    merged_segment: list[StepRead],
    start_prefix_hint: str,
    next_prefix_hint: str,
    dictionary: WordDictionary,
    prev_word: str = "",
    used_words: set[str] | None = None,
    last_strike_snap_idx: int = -1,
) -> tuple[TurnResult | None, str]:
    """Kembalikan `(TurnResult | None, reject_reason)`."""
    steps, start_prefix, next_prefix = _clean_trajectory(
        merged_segment,
        start_prefix_hint,
        next_prefix_hint,
        dictionary=dictionary,
        prev_word=prev_word,
    )
    if not steps:
        return None, f"awalan OCR tidak cocok '{start_prefix_hint}'" if start_prefix_hint else "empty"

    trajectory = [st.text for st in steps]

    typed_steps = [
        st for st in steps if (not start_prefix or st.text.startswith(start_prefix)) and len(st.text) > len(start_prefix)
    ]
    if not typed_steps:
        return None, "no_typing"

    # Aturan A (Jawaban Salah / Batal): berakhir kembali pada `start_prefix`
    if (
        start_prefix
        and len(steps) >= 2
        and len(steps[-1].text) <= len(start_prefix)
        and steps[-1].text == start_prefix
        and (steps[-1].duration_ms >= 65.0 or steps[-1].conf >= 0.55)
    ):
        return None, f"kembali ke awalan '{start_prefix}' (jawaban salah/batal)"

    # Jika ada indikator X (salah jawab) selama giliran ini, hanya langkah SESUDAH X terakhir
    # yang boleh menjadi kata diterima (langkah <= last_strike_snap_idx pasti ditolak game).
    strike_rejected_end = False
    if last_strike_snap_idx >= 0:
        post_strike = [st for st in steps if st.last_raw_idx > last_strike_snap_idx]
        post_typed = [
            st for st in post_strike
            if (not start_prefix or st.text.startswith(start_prefix)) and len(st.text) > len(start_prefix)
        ]
        if post_typed:
            effective_steps = post_strike
            last_step = post_typed[-1]
        else:
            strike_rejected_end = True
            effective_steps = list(steps)
            last_step = typed_steps[-1]
    else:
        effective_steps = list(steps)
        last_step = typed_steps[-1]

    if (
        len(effective_steps) >= 2
        and len(effective_steps[-2].text) > len(effective_steps[-1].text)
        and effective_steps[-2].text.startswith(effective_steps[-1].text)
        and effective_steps[-1].conf < 0.55
        and effective_steps[-1].duration_ms <= 60
        and effective_steps[-2].conf >= 0.78
    ):
        effective_steps = effective_steps[:-1]
        last_step = effective_steps[-1]

    consensus = _consensus_final_word(effective_steps, start_prefix)

    candidate = consensus
    if next_prefix:
        if last_step.text.endswith(next_prefix) and not consensus.endswith(next_prefix):
            candidate = last_step.text
        elif consensus.endswith(next_prefix) and not last_step.text.endswith(next_prefix):
            candidate = consensus
        elif last_step.text.endswith(next_prefix) and consensus.endswith(next_prefix):
            if last_step.text in dictionary and consensus not in dictionary:
                candidate = last_step.text
    else:
        if last_step.text in dictionary and consensus not in dictionary:
            candidate = last_step.text

    if next_prefix_hint and start_prefix and not strike_rejected_end and not candidate.endswith(next_prefix):
        # A late noisy crop can lose letters that were already read. Recover
        # an exact reading only when it agrees with both ends of the chain.
        matching_reads = {st.text for st in effective_steps
                          if st.conf >= .70 and len(st.text) > len(start_prefix)
                          and st.text.startswith(start_prefix) and st.text.endswith(next_prefix)}
        if len(matching_reads) == 1:
            candidate = matching_reads.pop()

    end_matched = bool(next_prefix and candidate.endswith(next_prefix))
    in_dict = candidate in dictionary
    reconstructed = False
    note = ""

    # Aturan S (Indikator X bertambah di akhir giliran tanpa ketikan valid sesudahnya):
    if strike_rejected_end and not end_matched:
        return None, f"ditolak indikator X ('{candidate}' salah jawab)"

    # Aturan B (Bukti Matematis Jawaban Salah): awalan giliran berikut tetap `start_prefix`
    # padahal kata yang diketik tidak berakhiran `next_prefix`
    if (
        next_prefix
        and start_prefix
        and next_prefix == start_prefix
        and not candidate.endswith(next_prefix)
        and (len(start_prefix) >= 2 or not in_dict)
    ):
        return None, f"jawaban salah '{candidate}' (awalan tetap '{start_prefix}')"

    # Aturan D (Kehabisan waktu tepat di tengah hapus bertahap freestyle):
    if not end_matched and _ended_mid_freestyle_erase(effective_steps, start_prefix, candidate):
        return None, f"berhenti di tengah hapus freestyle '{candidate}' (tidak diterima)"

    # Referensi ala Bridge/Website (`infRun(prev, next)`): cari kata kamus belum terpakai
    # yang diawali `start_prefix` dan diakhiri `next_prefix`
    bridge_cands: list[str] | None = None
    if start_prefix and next_prefix and len(next_prefix) <= 5:
        bridge_cands = dictionary.find_bridge_candidates(
            start_prefix, next_prefix, used_words=used_words, max_results=25
        )
        # 1. Kandidat unik Bridge (hanya 1 kata kamus cocok `start_prefix -> next_prefix`):
        #    Gunakan hanya bila OCR kurang yakin / ujung terpotong / beda tipis (jangan timpa kata OOV jelas!)
        if len(bridge_cands) == 1 and candidate != bridge_cands[0] and (not in_dict or not end_matched):
            bw = bridge_cands[0]
            dist = _levenshtein(candidate, bw)
            compat = (
                (not end_matched and (bw.startswith(candidate) or dist <= max(2, len(bw) // 3) or last_step.conf < 0.85))
                or (end_matched and abs(len(bw) - len(candidate)) <= 1 and dist <= 1)
                or (end_matched and last_step.min_conf < 0.78 and dist <= 2)
            )
            if compat:
                candidate = bw
                in_dict = True
                end_matched = True
                reconstructed = True
                note = "cocokkan Bridge (kandidat unik prev->next)"
        # 2. Kandidat Bridge sempit (2..25 kata): persempit memakai kesamaan OCR
        elif 2 <= len(bridge_cands) <= 25 and (not in_dict or not end_matched):
            ext = [w for w in bridge_cands if w.startswith(candidate) and len(w) <= len(candidate) + 3]
            if len(ext) == 1:
                candidate = ext[0]
                in_dict = True
                end_matched = True
                reconstructed = True
                note = "cocokkan Bridge (prev->next)"
            elif last_step.min_conf < 0.85:
                near_b = [w for w in bridge_cands if _levenshtein(candidate, w) == 1]
                if len(near_b) == 1:
                    candidate = near_b[0]
                    in_dict = True
                    end_matched = True
                    reconstructed = True
                    note = "cocokkan Bridge (koreksi 1 huruf)"

    if bridge_cands and len(bridge_cands) <= 25 and not end_matched and start_prefix_hint and next_prefix_hint:
        # A noisy bubble often adds junk after the real letters. Compare the
        # first typed evidence, and only recover a uniquely closest candidate.
        first_typed = typed_steps[0].text
        ranked = sorted((_levenshtein(first_typed, word), word) for word in bridge_cands)
        distance, closest = ranked[0]
        if distance <= 2 and (len(ranked) == 1 or ranked[1][0] > distance) and len(dictionary.find_completions(first_typed, next_prefix_hint, max_extra=4)) <= 1:
            candidate = closest
            in_dict = end_matched = reconstructed = True
            note = "koreksi OCR dengan awalan dan akhiran terverifikasi"

    # Cek typo OCR 1 huruf bila tidak ada di kamus dan ada huruf yang kurang yakin
    if not in_dict and len(candidate) >= 4 and last_step.min_conf < 0.85:
        near = dictionary.find_near_matches(candidate, start_prefix, next_prefix if end_matched else "")
        if len(near) == 1:
            candidate = near[0]
            in_dict = True
            end_matched = bool(next_prefix and candidate.endswith(next_prefix))
            note = "koreksi 1 huruf OCR"

    # Rekonstruksi huruf terakhir yang terlewat karena ketik terlalu cepat sebelum Enter
    if next_prefix and not end_matched and len(next_prefix) <= 4:
        max_extra = 4 if start_prefix_hint and next_prefix_hint and len(candidate) >= 5 else (2 if in_dict else 3)
        comps_all = dictionary.find_completions(candidate, next_prefix, max_extra=max_extra)
        direct = candidate + next_prefix
        if len(comps_all) == 1 and comps_all[0] == direct:
            candidate = direct
            in_dict = True
            end_matched = True
            reconstructed = True
            note = f"lengkapi akhiran '{next_prefix}' dari kamus"
        else:
            overlap_found = ""
            for k in range(1, min(len(candidate), len(next_prefix)) + 1):
                if candidate.endswith(next_prefix[:k]):
                    joined = candidate + next_prefix[k:]
                    if len(joined) <= len(candidate) + max_extra and joined in dictionary:
                        overlap_found = joined
                        break
            if overlap_found:
                candidate = overlap_found
                in_dict = True
                end_matched = True
                reconstructed = True
                note = f"lengkapi akhiran '{next_prefix}' (overlap) dari kamus"
            else:
                comps = dictionary.find_completions(candidate, next_prefix, max_extra=max_extra)
                if len(comps) == 1:
                    candidate = comps[0]
                    in_dict = True
                    end_matched = True
                    reconstructed = True
                    note = "rekonstruksi unik dari kamus"
                elif len(comps) > 1:
                    pass
                elif (
                    not in_dict
                    and not comps
                    and len(next_prefix) >= 2
                    and len(candidate) >= max(len(start_prefix) + 3, 6)
                    and not _looks_like_freestyle_gibberish(candidate)
                ):
                    # Kata luar kamus yang 1 huruf terakhirnya terpotong sebelum Enter (overlap >= 1 huruf)
                    for k in range(min(len(candidate), len(next_prefix)) - 1, 0, -1):
                        if candidate.endswith(next_prefix[:k]) and len(next_prefix) - k <= 2:
                            candidate = candidate + next_prefix[k:]
                            end_matched = True
                            reconstructed = True
                            note = f"lengkapi akhiran OOV '{next_prefix}'"
                            break

    # Aturan C (Deteksi Freestyle / Ketikan Acak yang Gagal atau Timeout):
    # Bila kata akhir di luar kamus, terlihat seperti keymash acak (`aslkkskddf`, `adknfnksnmk`),
    # DAN ujungnya tidak cocok dengan awalan giliran berikut -> tolak agar tidak mengotori hasil!
    if start_prefix_hint and not candidate.startswith(start_prefix_hint):
        return None, f"awalan OCR tidak cocok '{start_prefix_hint}'"
    if next_prefix_hint and not end_matched:
        return None, f"akhiran OCR tidak cocok '{next_prefix_hint}'"

    if not in_dict and not end_matched and _looks_like_freestyle_gibberish(candidate):
        return None, f"freestyle/ketikan acak '{candidate}' tidak diterima"

    # Bila 0 kandidat di kamus untuk `start_prefix -> next_prefix` dan OCR cocok ujung -> bukti kuat LUAR KAMUS!
    if not in_dict and end_matched and bridge_cands == [] and not note:
        note = "terkonfirmasi LUAR KAMUS (0 kandidat kamus)"

    return (
        TurnResult(
            word=candidate,
            trajectory=trajectory,
            start_prefix=start_prefix,
            next_prefix=next_prefix,
            in_dictionary=in_dict,
            end_matched=end_matched,
            reconstructed=reconstructed,
            note=note,
        ),
        "",
    )


def resolve_turns_detailed(
    raw_steps: list[StepRead],
    start_prefix_hint: str,
    next_prefix_hint: str,
    dictionary: WordDictionary,
    prev_word: str = "",
    used_words: set[str] | None = None,
    last_strike_snap_idx: int = -1,
) -> tuple[list[TurnResult], list[str]]:
    merged = _merge_raw_steps(raw_steps, dictionary, start_prefix_hint, next_prefix_hint)
    if not merged:
        return [], ["empty"]

    # A capture bounded by both game prompts already represents one turn.
    # OCR fragments inside it cannot establish another accepted word.
    if start_prefix_hint and next_prefix_hint:
        segments = [(merged, "")]
    else:
        segments = _split_merged_turns(merged, dictionary, prev_word=prev_word)
    results: list[TurnResult] = []
    rejects: list[str] = []
    cur_prev = prev_word.lower().strip()

    for idx, (seg_steps, seg_next_hint) in enumerate(segments):
        is_first = idx == 0
        is_last = idx == len(segments) - 1
        s_hint = start_prefix_hint if is_first else ""
        n_hint = next_prefix_hint if is_last else seg_next_hint

        res, reason = _resolve_single_segment(
            seg_steps,
            start_prefix_hint=s_hint,
            next_prefix_hint=n_hint,
            dictionary=dictionary,
            prev_word=cur_prev,
            used_words=used_words,
            last_strike_snap_idx=last_strike_snap_idx if is_last else -1,
        )
        if res is not None:
            results.append(res)
            cur_prev = res.word
        elif reason:
            rejects.append(reason)

    return results, rejects


def resolve_turns(
    raw_steps: list[StepRead],
    start_prefix_hint: str,
    next_prefix_hint: str,
    dictionary: WordDictionary,
    prev_word: str = "",
    used_words: set[str] | None = None,
    last_strike_snap_idx: int = -1,
) -> list[TurnResult]:
    results, _ = resolve_turns_detailed(
        raw_steps,
        start_prefix_hint,
        next_prefix_hint,
        dictionary,
        prev_word=prev_word,
        used_words=used_words,
        last_strike_snap_idx=last_strike_snap_idx,
    )
    return results


def resolve_turn(
    raw_steps: list[StepRead],
    start_prefix_hint: str,
    next_prefix_hint: str,
    dictionary: WordDictionary,
    prev_word: str = "",
) -> TurnResult | None:
    out = resolve_turns(raw_steps, start_prefix_hint, next_prefix_hint, dictionary, prev_word=prev_word)
    return out[0] if out else None
