"""Robot pembaruan jadwal ujian. Dijalankan GitHub Actions sekali sehari.
Aturan aman: jika sebuah situs gagal dibaca atau hasilnya tidak masuk akal,
data lama untuk sumber itu dipertahankan."""
import datetime as dt, io, json, re, signal, urllib.request
from urllib.parse import urljoin

BULAN_EN = {b: i for i, b in enumerate("January February March April May June July August September October November December".split(), 1)}
BULAN_ID = {b: i for i, b in enumerate("Januari Februari Maret April Mei Juni Juli Agustus September Oktober November Desember".split(), 1)}
KOTA = ["Jakarta", "Padang", "Denpasar", "Surabaya", "Makassar", "Malang", "Bandung"]
POLA_EN = r"(" + "|".join(BULAN_EN) + r")\s+(\d{1,2}),\s*(20\d\d)"


def unduh(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (jadwal-belajar-jepang; 1x sehari)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def teks(html):
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html).replace("&nbsp;", " ").replace("&#8211;", "-"))


def tgl_en(m):
    return dt.date(int(m[2]), BULAN_EN[m[0]], int(m[1])).isoformat()


def acara(sumber, judul, ujian, mulai=None, tutup=None, sampai=None, kota=(), catatan=""):
    return dict(sumber=sumber, judul=judul, ujian=ujian, ujianSampai=sampai, daftarMulai=mulai,
                daftarTutup=tutup, kota=list(kota), perkiraan=False, catatan=catatan)


# ---------- JFT-Basic (Prometric) ----------
def baca_jft(t):
    def rentang(label):
        hasil = []
        for bagian in re.split(label, t)[1:]:
            d = re.findall(POLA_EN, bagian[:220])
            if len(d) >= 2:
                pasangan = (tgl_en(d[0]), tgl_en(d[1]))
                if pasangan[0] < pasangan[1] and pasangan not in hasil:
                    hasil.append(pasangan)
        return sorted(hasil)

    ujian, daftar = rentang(r"Test period\s*:"), rentang(r"Reservation period\s*:")
    hasil = []
    for a, b in ujian:
        # pendaftaran yang cocok: tutup beberapa hari sebelum akhir periode ujian
        cocok = [d for d in daftar if d[0] < a and a < d[1] <= b]
        d = cocok[0] if cocok else (None, None)
        hasil.append(acara("jft", f"JFT-Basic periode {a[:7]} s.d. {b[:7]}", a, d[0], d[1], b,
                           catatan="Ujian komputer. Pilih tanggal dan lokasi di Prometric."))
    assert hasil, "periode ujian tidak ditemukan"
    return hasil


# ---------- NAT-TEST (PDF jadwal) ----------
def baca_nat(baris, judul):
    tahun = int(re.search(r"(20\d\d)\s*PBT", judul)[1])
    hasil = {}
    for b in baris:
        d = re.findall(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)", b)
        kota = [k for k in KOTA if k in b]  # nama kota ini hanya ada di blok Indonesia
        if len(d) != 2 or not kota:
            continue
        (bt, ht), (bu, hu) = [(int(x), int(y)) for x, y in d]
        ujian = dt.date(tahun, bu, hu)
        tutup = dt.date(tahun - 1 if bt > bu else tahun, bt, ht)
        if ujian.weekday() == 6 and tutup < ujian:
            hasil[ujian] = acara("nat", f"NAT-TEST {ujian:%m/%Y}", ujian.isoformat(), tutup=tutup.isoformat(), kota=kota,
                                 catatan="Batas daftar bisa berbeda di tiap penyelenggara kota.")
    assert len(hasil) >= 6, f"hanya {len(hasil)} sesi terbaca"
    return [hasil[k] for k in sorted(hasil)]


def ambil_nat():
    import pdfplumber
    data = unduh("https://nat-test.jp/documents/nat-test_schedule_next_year.pdf")
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        judul = " ".join(p.extract_text() or "" for p in pdf.pages)
        baris = judul.splitlines()
        for p in pdf.pages:
            for tabel in p.extract_tables():
                baris += [" ".join((c or "").replace("\n", " ") for c in row) for row in tabel]
    return baca_nat(baris, judul)


# ---------- JLPT ----------
def baca_jlpt_tanggal(t, hari_ini):
    bagian = t[t.index("Test Dates"):][:400]
    d = sorted({tgl_en(m) for m in re.findall(POLA_EN, bagian)})
    d = [x for x in d if x >= hari_ini and x[5:7] in ("07", "12")]
    assert d, "belum ada tanggal ujian baru"
    return d


def baca_jlpt_indonesia(t):
    pola = r"(\d{1,2})\s+(" + "|".join(BULAN_ID) + r")(?:\s+(20\d\d))?"
    def cari(label, jumlah):
        d = re.findall(pola, t[t.index(label):][:200])[:jumlah]
        assert len(d) == jumlah, label + " tidak terbaca"
        return d
    a, b = cari("Jadwal Pendaftaran", 2)
    u = cari("Jadwal Ujian", 1)[0]
    ubah = lambda x, th: dt.date(int(x[2] or th), BULAN_ID[x[1]], int(x[0])).isoformat()
    ujian = ubah(u, 0)
    mulai, tutup = ubah(a, ujian[:4]), ubah(b, ujian[:4])
    assert mulai <= tutup < ujian
    return ujian, mulai, tutup


def ambil_jlpt(sumber, hari_ini, lama):
    """Gabungkan tanggal resmi jlpt.jp (dan pengumuman panitia Indonesia) ke data lama."""
    hasil = [dict(a) for a in lama if a["sumber"] == sumber]

    def pasang(ujian, mulai=None, tutup=None):
        nama = "Juli" if ujian[5:7] == "07" else "Desember"
        judul = f"JLPT {nama} {ujian[:4]}" + (" (ujian di Jepang)" if sumber == "jlpt_jp" else "")
        lamanya = next((a for a in hasil if a["ujian"][:7] == ujian[:7]), None)
        if not lamanya:
            lamanya = acara(sumber, judul, ujian)
            hasil.append(lamanya)
        lamanya.update(judul=judul, ujian=ujian, perkiraan=False, catatan="Tanggal dari pengumuman resmi.")
        if tutup:
            lamanya.update(daftarMulai=mulai, daftarTutup=tutup)

    berhasil = False
    try:
        for u in baca_jlpt_tanggal(teks(unduh("https://www.jlpt.jp/sp/e/").decode("utf-8", "replace")), hari_ini):
            pasang(u)
            berhasil = True
    except Exception as e:
        print(sumber, "jlpt.jp:", e)
    if sumber == "jlpt_id":
        try:
            dasar = "https://jlptonline.or.id/"
            beranda = unduh(dasar).decode("utf-8", "replace")
            tautan = {urljoin(dasar, x) for x in re.findall(r'href="([^"]*pendaftaran-ujian-jlpt[^"]*)"', beranda)}
            for url in sorted(tautan, reverse=True)[:3]:  # cukup 3 pengumuman
                try:
                    u, m, tp = baca_jlpt_indonesia(teks(unduh(url).decode("utf-8", "replace")))
                    if u >= hari_ini:
                        pasang(u, m, tp)
                        berhasil = True
                except Exception as e:
                    print(url, e)
        except Exception as e:
            print("jlptonline:", e)
    assert berhasil, "tidak ada data baru yang terbaca"
    return hasil


def waktu_habis(*_):
    raise TimeoutError("situs terlalu lama menjawab")


def main():
    signal.signal(signal.SIGALRM, waktu_habis)  # batas waktu per sumber (Linux)
    with open("jadwal.json", encoding="utf-8") as f:
        data = json.load(f)
    sekarang = dt.datetime.now(dt.timezone(dt.timedelta(hours=7)))
    hari_ini = sekarang.date().isoformat()
    robot = {
        "jlpt_id": lambda: ambil_jlpt("jlpt_id", hari_ini, data["acara"]),
        "jlpt_jp": lambda: ambil_jlpt("jlpt_jp", hari_ini, data["acara"]),
        "jft": lambda: baca_jft(teks(unduh(data["sumber"]["jft"]["url"]).decode("utf-8", "replace"))),
        "nat": ambil_nat,
    }
    for sumber, fungsi in robot.items():
        try:
            signal.alarm(60)
            baru = fungsi()
            # jangan ganti data dengan jadwal yang sudah lewat semua
            assert any((a["ujianSampai"] or a["ujian"]) >= hari_ini for a in baru), "semua jadwal sudah lewat"
            data["acara"] = [a for a in data["acara"] if a["sumber"] != sumber] + baru
            data["sumber"][sumber]["status"] = "ok"
        except Exception as e:
            print(sumber, "GAGAL:", e)
            data["sumber"][sumber]["status"] = "gagal"
        finally:
            signal.alarm(0)
    data["dicek"] = sekarang.isoformat(timespec="seconds")
    with open("jadwal.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
