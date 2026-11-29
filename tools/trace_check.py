"""İzlenebilirlik denetim betiği (CR-02).

Depodaki kayıtların CM planına uyup uymadığını ölçer ve bir rapor üretir:
  1. Commit mesajı kuralı: her commit (birleştirme hariç) CR-nn/PR-nn ve [REQ-SW-nnn] taşıyor mu?
  2. Birleştirme kaydı: main üzerindeki her birleştirme commit'i bir PR numarasına bağlı mı?
  3. Sürüm → gereklilik zinciri: her etiket için etiket → PR → commit → talep → gereklilik
     halkaları sayılır; eksik halka "kopuk" sayılır.
  4. Gereklilik → sürüm (ters yön): her gereklilik hangi sürümlerde yer alıyor?
  5. (İsteğe bağlı) GitHub API ile PR onay kayıtları: GITHUB_TOKEN ve GITHUB_REPOSITORY verilirse.

Kullanım:  python tools/trace_check.py [--since v1.0.0] [--head <sha>] [--json rapor.json] [--md rapor.md]
Çıkış kodu: kural ihlali veya kopuk halka varsa 1, yoksa 0.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request

TALEP = re.compile(r"\b(CR|PR)-(\d+)\b")
GEREK = re.compile(r"\[(REQ-SW-\d+)\]")
PRNO = re.compile(r"(?:PR|pull request) #(\d+)")
RELEASE_MSG = re.compile(r"^release/")


def git(*args):
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8").strip()


def commits(rng):
    out = git("log", "--format=%H%x01%P%x01%s", rng)
    rows = []
    for line in out.splitlines():
        h, parents, subject = line.split("\x01")
        rows.append({"hash": h[:7], "merge": len(parents.split()) > 1, "subject": subject})
    return rows


def tag_list():
    tags = git("tag", "--sort=version:refname").split()
    return [t for t in tags if re.match(r"^v\d+\.\d+\.\d+$", t)]


def tag_message(tag):
    """Etiket notu: açıklamalı (annotated) etiketin mesajı; hafif (lightweight) etikette
    GitHub sürüm notu (API erişimi varsa). Her ikisi de yoksa boş döner."""
    try:
        if git("cat-file", "-t", tag) == "tag":
            return git("tag", "-l", "--format=%(contents)", tag)
    except subprocess.CalledProcessError:
        return ""
    repo, tok = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if repo and tok:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/releases/tags/{tag}",
            headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r).get("body", "") or ""
        except Exception:
            return ""
    return ""


def github_reviews(pr):
    repo, tok = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not (repo and tok):
        return None
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/pulls/{pr}/reviews",
        headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        return [x["user"]["login"] for x in data if x.get("state") == "APPROVED"]
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None, help="başlangıç etiketi (varsayılan: ilk commit)")
    ap.add_argument("--head", default="HEAD", help="denetlenecek uç commit (CI'da PR'ın kendi ucu; sentetik birleştirme değil)")
    ap.add_argument("--json", default=None)
    ap.add_argument("--md", default=None)
    a = ap.parse_args()

    rng = f"{a.since}..{a.head}" if a.since else a.head
    rows = commits(rng)
    report = {"commit_kurali": [], "birlestirme": [], "zincir": [], "gereklilik_surum": {}, "onaylar": {}}
    bad = 0

    # 1) commit mesajı kuralı
    for c in rows:
        if c["merge"]:
            continue
        ok = bool(TALEP.search(c["subject"]) and GEREK.search(c["subject"])) or bool(RELEASE_MSG.match(c["subject"]))
        report["commit_kurali"].append({"hash": c["hash"], "ok": ok, "subject": c["subject"]})
        bad += 0 if ok else 1

    # 2) birleştirme kaydı
    for c in rows:
        if not c["merge"]:
            continue
        m = PRNO.search(c["subject"])
        ok = bool(m) or "geri birleştirme" in c["subject"]
        report["birlestirme"].append({"hash": c["hash"], "pr": int(m.group(1)) if m else None, "ok": ok, "subject": c["subject"]})
        bad += 0 if ok else 1

    # 3) sürüm → gereklilik zinciri
    tags = tag_list()
    prev = None
    for t in tags:
        msg = tag_message(t)
        prs = sorted({int(x) for x in PRNO.findall(msg)} | {int(x) for x in re.findall(r"#(\d+)", msg)})
        rng_t = f"{prev}..{t}" if prev else t
        cs = commits(rng_t)
        halka = {"etiket": t, "pr": prs, "birlestirme": [], "commit": [], "talep": set(), "gereklilik": set()}
        for c in cs:
            if c["merge"]:
                m = PRNO.search(c["subject"])
                if m:
                    halka["birlestirme"].append(int(m.group(1)))
            else:
                halka["commit"].append(c["hash"])
                halka["talep"] |= {f"{k}-{n}" for k, n in TALEP.findall(c["subject"])}
                halka["gereklilik"] |= set(GEREK.findall(c["subject"]))
        kopuk = []
        if not prs:
            kopuk.append("etiket mesajında PR listesi yok")
        if prs and not set(prs) <= set(halka["birlestirme"]) and not (prev is None):
            # etiket notundaki PR'lar bu aralıktaki birleştirmelerde olmalı (ilk sürümde aralık = tüm geçmiş)
            eksik = sorted(set(prs) - set(halka["birlestirme"]))
            if eksik:
                kopuk.append(f"etiket notundaki PR'lar aralıkta birleştirilmemiş: {eksik}")
        if not halka["talep"]:
            kopuk.append("talep numarası taşıyan commit yok")
        if not halka["gereklilik"]:
            kopuk.append("gereklilik numarası taşıyan commit yok")
        halka_sayisi = 6 if not kopuk else 6 - len(kopuk)
        report["zincir"].append({
            "etiket": t, "pr": prs, "birlestirme": halka["birlestirme"], "commit_sayisi": len(halka["commit"]),
            "talep": sorted(halka["talep"]), "gereklilik": sorted(halka["gereklilik"]),
            "halka": halka_sayisi, "kopuk": kopuk,
        })
        bad += len(kopuk)
        for g in halka["gereklilik"]:
            report["gereklilik_surum"].setdefault(g, []).append(t)
        prev = t

    # 5) onaylar (varsa)
    all_prs = sorted({p for z in report["zincir"] for p in z["pr"]} | {b["pr"] for b in report["birlestirme"] if b["pr"]})
    for p in all_prs:
        rv = github_reviews(p)
        if rv is not None:
            report["onaylar"][p] = rv
            if not rv:
                bad += 1

    report["ozet"] = {
        "commit": len(report["commit_kurali"]), "commit_uyumlu": sum(1 for x in report["commit_kurali"] if x["ok"]),
        "birlestirme": len(report["birlestirme"]), "birlestirme_uyumlu": sum(1 for x in report["birlestirme"] if x["ok"]),
        "etiket": len(tags), "kopuk_halka": sum(len(z["kopuk"]) for z in report["zincir"]),
        "ihlal": bad,
    }

    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    md = render_md(report)
    if a.md:
        with open(a.md, "w", encoding="utf-8") as f:
            f.write(md)
    print(md)
    return 1 if bad else 0


def render_md(r):
    o = r["ozet"]
    L = ["# İzlenebilirlik denetim raporu", ""]
    L.append(f"- Commit mesajı kuralı: {o['commit_uyumlu']}/{o['commit']} uyumlu")
    L.append(f"- Birleştirme kaydı: {o['birlestirme_uyumlu']}/{o['birlestirme']} PR'a bağlı")
    L.append(f"- Etiket: {o['etiket']}, kopuk halka: {o['kopuk_halka']}")
    if r["onaylar"]:
        L.append("- PR onayları: " + ", ".join(f"#{p}: {', '.join(v) or 'YOK'}" for p, v in sorted(r["onaylar"].items())))
    L.append(f"- Toplam ihlal: {o['ihlal']}")
    L += ["", "## Sürüm → gereklilik zinciri", "", "| Etiket | PR | Commit | Talep | Gereklilik | Halka | Kopuk |", "|---|---|---|---|---|---|---|"]
    for z in r["zincir"]:
        L.append(f"| {z['etiket']} | {', '.join('#'+str(p) for p in z['pr'])} | {z['commit_sayisi']} | {', '.join(z['talep'])} | {', '.join(z['gereklilik'])} | {z['halka']}/6 | {'; '.join(z['kopuk']) or '—'} |")
    L += ["", "## Gereklilik → sürüm (ters yön)", "", "| Gereklilik | Sürümler |", "|---|---|"]
    for g, ts in sorted(r["gereklilik_surum"].items()):
        L.append(f"| {g} | {', '.join(ts)} |")
    kotu = [c for c in r["commit_kurali"] if not c["ok"]]
    if kotu:
        L += ["", "## Kural ihlali olan commit'ler", ""] + [f"- {c['hash']} {c['subject']}" for c in kotu]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    sys.exit(main())
