import asyncio
import csv
import os
import random
import re
import sys
import time
from datetime import datetime
from playwright.async_api import async_playwright

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

MEMBER_NAME     = "KEZIA"
BASE_DIR        = os.path.dirname(os.path.abspath(__file__))
INPUT_USERS_CSV = os.path.join(BASE_DIR, "users_kezia.csv")
OUTPUT_USER_CSV = os.path.join(BASE_DIR, "RawUserMetadata_kezia.csv")
PROGRESS_CSV    = os.path.join(BASE_DIR, "Master_UserMetadata_Top10_Progress.csv")
PROFILE_DIR     = os.path.abspath(os.path.join(BASE_DIR, "..", "threads_profile"))
THREADS_BASE    = "https://www.threads.net"

RAWUSER_HEADERS = [
    "username", "display_name", "joined_date", "based_in",
    "is_verified_meta", "bio", "followers_count", "interests", "scraped_at"
]

def now_str():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

def parse_count(text):
    if not text:
        return "0"
    text = text.strip().lower().replace(",", ".")
    try:
        if "jt" in text or "m" in text:
            return str(int(float(re.sub(r"[^\d.]", "", text)) * 1_000_000))
        elif "rb" in text or "k" in text:
            return str(int(float(re.sub(r"[^\d.]", "", text)) * 1_000))
        else:
            cleaned = re.sub(r"[^\d]", "", text)
            return str(int(cleaned)) if cleaned else "0"
    except Exception:
        return "0"

def load_target_users():
    if not os.path.exists(INPUT_USERS_CSV):
        print(f"[ERROR] File input {INPUT_USERS_CSV} tidak ditemukan!")
        return []
    users = []
    with open(INPUT_USERS_CSV, "r", encoding="utf-8-sig", errors="ignore") as f:
        reader = csv.DictReader(f)
        for row in reader:
            u = (row.get("username") or "").strip()
            if u:
                users.append(u)
    return users

def load_already_scraped_users():
    done = set()
    for fpath in [OUTPUT_USER_CSV, PROGRESS_CSV]:
        if os.path.exists(fpath):
            try:
                with open(fpath, "r", encoding="utf-8-sig", errors="ignore") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        u = (row.get("username") or "").strip().lower()
                        if u:
                            done.add(u)
            except Exception:
                pass
    return done

def save_single_user(user_data):
    for fpath in [OUTPUT_USER_CSV, PROGRESS_CSV]:
        file_exists = os.path.isfile(fpath)
        try:
            with open(fpath, "a", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=RAWUSER_HEADERS)
                if not file_exists:
                    writer.writeheader()
                writer.writerow(user_data)
        except Exception as e:
            print(f"  [WARN] Gagal menulis ke {os.path.basename(fpath)}: {e}")

async def scrape_single_user(page, username):
    profile_url = f"{THREADS_BASE}/@{username}"
    user_data = {
        "username"        : username,
        "display_name"    : username,
        "joined_date"     : "",
        "based_in"        : "",
        "is_verified_meta": "False",
        "bio"             : "",
        "followers_count" : "0",
        "interests"       : "",
        "scraped_at"      : now_str(),
    }

    user_page = await page.context.new_page()
    try:
        await user_page.goto(profile_url, wait_until="commit", timeout=25000)
        try:
            await user_page.wait_for_selector("h1, [role='main']", timeout=10000)
        except Exception:
            pass
        await user_page.wait_for_timeout(2500)


        profile_info = await user_page.evaluate(r"""
        (targetUser) => {
            let display_name = "";
            let bio = "";
            let followers_count = "0";
            let is_verified_meta = false;
            let interests = [];

            // A. Display Name
            const h1List = Array.from(document.querySelectorAll('h1'));
            for (const h of h1List) {
                const box = h.getBoundingClientRect();
                const t = h.innerText ? h.innerText.trim() : "";
                if (!t) continue;
                if (h.getAttribute('translate') === 'no') {
                    display_name = t;
                    break;
                }
                if (box.y > 60 && box.y < 600) {
                    display_name = t;
                    break;
                }
            }
            if (!display_name && h1List.length > 0) {
                display_name = h1List[0].innerText ? h1List[0].innerText.trim() : "";
            }

            // B. Verified Badge
            const verifiedSvg = document.querySelector('svg[aria-label*="erified"], svg[aria-label*="erifikasi"]');
            if (verifiedSvg) {
                is_verified_meta = true;
            }

            // C. Followers Count
            const allEls = Array.from(document.querySelectorAll('span, div, a'));
            for (const el of allEls) {
                const t = el.innerText ? el.innerText.trim() : "";
                if (/[\d.,]+\s*(?:rb|jt|k|m)?\s*(?:pengikut|followers?)/i.test(t)) {
                    const titled = el.querySelector('[title]');
                    if (titled && titled.getAttribute('title')) {
                        const rawTitle = titled.getAttribute('title').trim().replace(/[.,\s]/g, "");
                        if (/^\d+$/.test(rawTitle)) {
                            followers_count = rawTitle;
                            break;
                        }
                    }
                    const m = t.match(/([\d.,]+\s*(?:rb|jt|k|m)?)\s*(?:pengikut|followers?)/i);
                    if (m) {
                        followers_count = m[1];
                        break;
                    }
                }
            }

            // D. Interests
            const tagLinks = document.querySelectorAll('a[href*="serp_type=tags"]');
            for (const a of tagLinks) {
                const txt = a.innerText ? a.innerText.trim() : "";
                if (txt && !interests.includes(txt)) {
                    interests.push(txt);
                }
            }

            // E. Bio
            const tablist = document.querySelector('[role="tablist"]');
            const uiExclude = [
                "utas baru", "new thread", "untuk anda", "for you", "mengikuti", "following",
                "pengikut", "followers", "threads", "balasan", "replies", "reposts", "kirim ulang",
                "sorotan", "highlights", "sebutan", "mention", "cari", "search", "pesan",
                "messages", "ikuti", "follow", "edit profil", "bagikan profil", "share profile",
                "keluar", "masuk", "beranda", "aktivitas"
            ];

            const spans = Array.from(document.querySelectorAll('span[dir="auto"]'));
            for (const s of spans) {
                if (tablist && !(s.compareDocumentPosition(tablist) & Node.DOCUMENT_POSITION_FOLLOWING)) {
                    continue;
                }
                if (s.closest('[role="navigation"]') || s.closest('nav') || s.closest('[role="tablist"]')) {
                    continue;
                }
                const st = s.innerText ? s.innerText.trim() : "";
                const stLower = st.toLowerCase();
                if (st.length > 0 &&
                    st !== display_name &&
                    st !== targetUser &&
                    st !== `@${targetUser}` &&
                    !uiExclude.includes(stLower) &&
                    !stLower.includes("pengikut") &&
                    !stLower.includes("follower") &&
                    !stLower.startsWith("threads.net/") &&
                    !s.querySelector('h1')) {
                    bio = st;
                    break;
                }
            }

            return {
                display_name,
                bio,
                followers_count,
                is_verified_meta,
                interests: interests.join(", ")
            };
        }
        """, username)

        if profile_info.get("display_name"):
            user_data["display_name"] = profile_info["display_name"]
        user_data["bio"] = profile_info.get("bio") or ""
        user_data["followers_count"] = parse_count(profile_info.get("followers_count") or "0")
        user_data["interests"] = profile_info.get("interests") or ""
        if profile_info.get("is_verified_meta"):
            user_data["is_verified_meta"] = "True"


        try:
            coords = await user_page.evaluate(r"""
            () => {
                const allSvgs = Array.from(document.querySelectorAll('svg'));
                for (const s of allSvgs) {
                    const box = s.getBoundingClientRect();
                    const path = s.querySelector('path')?.getAttribute('d') || '';
                    const title = s.querySelector('title')?.textContent || '';
                    const aria = s.getAttribute('aria-label') || '';

                    const is3Dots = (
                        title.toLowerCase().includes('more') ||
                        title.toLowerCase().includes('lainnya') ||
                        aria.toLowerCase().includes('more') ||
                        aria.toLowerCase().includes('lainnya') ||
                        path.includes('M7 10.75') ||
                        path.includes('M12 1c6.075')
                    );

                    if (is3Dots && box.y > 70 && box.y < 650 && box.width > 0 && box.height > 0) {
                        return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
                    }
                }
                return null;
            }
            """)

            if coords:
                await user_page.mouse.click(coords["x"], coords["y"])
                await user_page.wait_for_timeout(1200)

                about_loc = user_page.locator("text=/Tentang profil ini|About this profile/i").first
                if await about_loc.count() > 0:
                    await about_loc.click()
                    await user_page.wait_for_timeout(1500)

                    dialog_data = await user_page.evaluate(r"""
                    () => {
                        let joined = "";
                        let based = "";
                        let verified_dialog = false;
                        let name_from_dialog = "";

                        const dialog = document.querySelector('[aria-label="About this profile"], [aria-label="Tentang profil ini"], [role="dialog"]') || document.body;
                        const text = dialog.innerText || "";

                        if (/verified by meta|diverifikasi oleh meta/i.test(text)) {
                            verified_dialog = true;
                        }
                        if (dialog.querySelector('svg[aria-label*="erified"], svg[aria-label*="erifikasi"]')) {
                            verified_dialog = true;
                        }

                        const lines = text.split('\n').map(l => l.trim()).filter(Boolean);
                        for (let i = 0; i < lines.length; i++) {
                            const l = lines[i].toLowerCase();
                            if ((l === "nama" || l === "name") && i + 1 < lines.length) {
                                const rawName = lines[i + 1];
                                const clean = rawName.split("(@")[0].trim();
                                if (clean) name_from_dialog = clean;
                            }
                            if ((l === "bergabung" || l === "joined") && i + 1 < lines.length) {
                                const raw = lines[i + 1];
                                const m = raw.match(/([A-Za-z]+(?:\s+\d{1,2})?,?\s+\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4})/);
                                joined = m ? m[1] : raw.split('Â·')[0].trim();
                            }
                            if ((l === "berlokasi di" || l === "based in" || l === "lokasi") && i + 1 < lines.length) {
                                based = lines[i + 1].split('Â·')[0].trim();
                            }
                        }

                        return { joined, based, verified_dialog, name_from_dialog };
                    }
                    """)

                    if dialog_data.get("name_from_dialog"):
                        user_data["display_name"] = dialog_data["name_from_dialog"]
                    if dialog_data.get("joined"):
                        user_data["joined_date"] = dialog_data["joined"]
                    if dialog_data.get("based"):
                        user_data["based_in"] = dialog_data["based"]
                    if dialog_data.get("verified_dialog"):
                        user_data["is_verified_meta"] = "True"

                    await user_page.keyboard.press("Escape")
                    await user_page.wait_for_timeout(400)
        except Exception:
            pass

    except Exception as e:
        print(f"  [WARN] Kendala @{username}: {e}")
    finally:
        await user_page.close()

    return user_data

async def main():
    print("=" * 70)
    print(f"  SCRAPING METADATA USER TOP 10 -- JATAH: {MEMBER_NAME}")
    print(f"  File Target User: {os.path.basename(INPUT_USERS_CSV)}")
    print(f"  File Output     : {os.path.basename(OUTPUT_USER_CSV)}")
    print("=" * 70)

    target_users = load_target_users()
    already_done = load_already_scraped_users()
    remaining = [u for u in target_users if u.lower() not in already_done]

    print(f"-> Total jatah user di batch ini: {len(target_users):,} akun")
    print(f"-> Sudah selesai (termasuk 600) : {len(target_users) - len(remaining):,} akun")
    print(f"-> Sisa yang harus di-scrape    : {len(remaining):,} akun")
    print("=" * 70)

    if not remaining:
        print("\n[SELESAI] Semua user pada batch ini sudah selesai di-scrape 100%!")
        return

    print("\nPilihan kuota pengerjaan untuk sesi ini:")
    print("  [1] Scrape 250 akun (~25 - 30 menit) [Rekomendasi per sesi]")
    print("  [2] Scrape 500 akun (~50 menit)")
    print("  [3] Masukkan jumlah manual (Ketik angka bebas)")
    print("  [4] Scrape SEMUA sisa akun sampai selesai")
    pilihan = input(">> Masukkan nomor pilihan [1/2/3/4] (default 1): ").strip()

    if pilihan == "1" or pilihan == "":
        limit_count = 250
    elif pilihan == "2":
        limit_count = 500
    elif pilihan == "3":
        try:
            custom_input = input("   >> Masukkan jumlah akun yang ingin di-scrape: ").strip()
            limit_count = int(custom_input)
        except Exception:
            print("   [WARN] Input tidak valid, menggunakan default 250 akun.")
            limit_count = 250
    elif pilihan == "4":
        limit_count = len(remaining)
    else:
        limit_count = 250

    limit_count = min(limit_count, len(remaining))
    to_scrape = remaining[:limit_count]

    print(f"\n-> Memulai scraping untuk {len(to_scrape)} akun pada sesi ini...\n")

    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=PROFILE_DIR,
            headless=False,
            args=["--start-maximized"],
            viewport=None,
            locale="id-ID",
            timezone_id="Asia/Jakarta",
        )
        page = context.pages[0] if context.pages else await context.new_page()

        print("[BROWSER] Membuka Threads.net...")
        try:
            await page.goto(THREADS_BASE, wait_until="commit", timeout=45000)
        except Exception:
            pass
        await page.wait_for_timeout(3000)

        print("\nINSTRUKSI LOGIN:")
        print("- Jika belum login di Chrome, silakan login terlebih dahulu.")
        print("- Jika SUDAH login, langsung tekan ENTER di terminal ini.")
        input(">> Tekan ENTER setelah siap: ")

        sukses = 0
        for i, username in enumerate(to_scrape, 1):
            print(f"[{i}/{len(to_scrape)}] Mengambil data @{username}...")
            u_data = await scrape_single_user(page, username)
            save_single_user(u_data)
            sukses += 1

            disp = u_data.get("display_name") or "-"
            foll = u_data.get("followers_count") or "0"
            loc = u_data.get("based_in") or "-"
            joined = u_data.get("joined_date") or "-"
            verif = "Verified" if u_data.get("is_verified_meta") == "True" else "No"
            print(f"    -> [OK] {disp} | F:{foll} | Join:{joined} | Loc:{loc} | {verif}")

            print("    -> [JEDA] Istirahat 5 detik agar aman dan tidak nge-burst...")
            await asyncio.sleep(5.0)

        print("\n" + "=" * 70)
        print(f"  SESI INI SELESAI! Berhasil mengambil {sukses} profil.")
        print(f"  Tersimpan otomatis di: {OUTPUT_USER_CSV}")
        print(f"  Serta ter-merge otomatis di: {PROGRESS_CSV}")
        print("  Catatan: Anda bisa menjalankan script ini lagi kapan saja untuk melanjutkan.")
        print("=" * 70)
        input("\nTekan ENTER untuk menutup browser...")
        await context.close()

if __name__ == "__main__":
    asyncio.run(main())
