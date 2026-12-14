import asyncio
import csv
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta
from playwright.async_api import async_playwright


if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


NAMA_ORANG    = "ISNA (Impact)"
KEYWORDS      = [
    "Asap Karhutla",
    "ISPA Karhutla",
    "Pembatalan Penerbangan",
    "Sekolah Diliburkan",
]

PERIODS       = [
    (2026, 7),
    (2026, 8),
    (2026, 9),
    (2026, 10),
]

MAX_TOTAL_DATA_PER_KW = 1000
MAX_REPLIES_PER_POST  = 10
MAX_DEPTH             = 5
MAX_CHILDREN_PER_P    = 10

OUTPUT_DIR   = os.path.join("data", "isna")
PROFILE_DIR  = os.path.abspath("./threads_profile")
THREADS_BASE = "https://www.threads.net"


RAWPOST_HEADERS = [
    "post_id", "text", "username", "created_time", "permalink",
    "mention_username", "replies",
    "search_keyword", "keyword_category", "is_relevant", "scraped_at"
]
RAWREPLY_HEADERS = [
    "reply_id", "post_id", "parent_id", "root_comment_id", "depth",
    "username", "reply_to_username", "text", "created_time",
    "replies", "mention_username", "link", "scraped_at"
]
RAWUSER_HEADERS = [
    "username", "display_name", "joined_date", "based_in",
    "is_verified_meta", "bio", "followers_count", "interests", "scraped_at"
]


KEYWORD_CATEGORY = {
    "Asap Karhutla"         : "Impact",
    "ISPA Karhutla"         : "Impact",
    "Pembatalan Penerbangan": "Impact",
    "Sekolah Diliburkan"    : "Impact",
}


def slug(text):

    return re.sub(r"[^\w]", "_", text).lower()

def period_label(year, month):

    return f"{year}_{month:02d}"

def get_month_date_range(year, month):

    first_day = datetime(year, month, 1)
    day_before = first_day - timedelta(days=1)
    after_date = day_before.strftime("%Y-%m-%d")

    if month == 12:
        next_month_first = datetime(year + 1, 1, 1)
    else:
        next_month_first = datetime(year, month + 1, 1)
    before_date = next_month_first.strftime("%Y-%m-%d")

    return after_date, before_date

def ensure_output_dir():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

def save_to_csv(filepath, headers, rows):
    try:
        file_exists = os.path.isfile(filepath)
        need_header = not file_exists
        if file_exists:
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    first_line = f.readline().strip()
                if first_line != ",".join(headers):
                    need_header = True
                    file_exists = False
            except Exception:
                pass
        mode = "a" if file_exists else "w"
        with open(filepath, mode, newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            if need_header:
                writer.writeheader()
            writer.writerows(rows)
        print(f"  [OK] Tersimpan -> {filepath} ({len(rows)} baris baru)")
    except PermissionError:
        alt = filepath.replace(".csv", f"_{int(datetime.now().timestamp())}.csv")
        with open(alt, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            writer.writerows(rows)
        print(f"  [WARN] File terkunci! Disimpan ke -> {alt}")

def now_str():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

def extract_mentions(text):
    if not text:
        return ""
    mentions = re.findall(r"@([\w.]+)", text)
    return ", ".join(mentions) if mentions else ""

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

def parse_date(raw):

    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        pass
    now = datetime.now()
    patterns = [
        (r"(\d+)\s*(?:detik|sec|s\b)", "seconds"),
        (r"(\d+)\s*(?:menit|min)",     "minutes"),
        (r"(\d+)\s*(?:jam|hour|h\b)",  "hours"),
        (r"(\d+)\s*(?:hari|day|d\b)",  "days"),
        (r"(\d+)\s*(?:minggu|week|w\b)","weeks"),
    ]
    for pat, unit in patterns:
        m = re.search(pat, raw.lower())
        if m:
            return (now - timedelta(**{unit: int(m.group(1))})).strftime("%Y-%m-%d %H:%M:%S")
    return raw

def is_in_period(created_time_str, year, month):

    if not created_time_str:
        return False
    try:
        dt = datetime.strptime(created_time_str, "%Y-%m-%d %H:%M:%S")
        return dt.year == year and dt.month == month
    except Exception:
        return False

def clean_text(text):
    if not text:
        return ""
    return re.sub(r"\s+", " ", str(text)).strip()


JS_EXTRACT_CHILDREN = r"""
() => {
    let nodes = [];
    for (const s of ['[data-pressable-container="true"]', 'article', 'div[role="article"]']) {
        const l = document.querySelectorAll(s);
        if (l.length > 0) { nodes = Array.from(l); break; }
    }
    const metricRe = /^\d+\s*(?:suka|like|balas|repl|repost|kutip|tayangan|view|jam|hari|detik|menit|m|h|d|w|s)$/i;
    const out = [];
    for (const n of nodes) {
        const a = Array.from(n.querySelectorAll('a[href*="/post/"]'))
            .find(x => /\/@[^/]+\/post\/[^/?#]+/.test(x.getAttribute('href') || ''));
        if (!a) continue;
        const m = a.getAttribute('href').match(/\/@([^/]+)\/post\/([^/?#]+)/);
        if (!m) continue;
        const username = m[1], id = m[2];
        const t = n.querySelector('time');
        const dt = t ? (t.getAttribute('datetime') || t.textContent || '') : '';
        let text = '';
        n.querySelectorAll('span[dir="auto"], div[dir="auto"]').forEach(e => {
            const v = (e.innerText || '').replace(/\s+/g, ' ').trim();
            if (!v || v === username || v === '@' + username) return;
            if (metricRe.test(v)) return;
            if (v.length > text.length) text = v;
        });
        let repliesCount = 0, likesCount = 0;
        n.querySelectorAll('svg').forEach(svg => {
            const t = (svg.getAttribute('title') || svg.querySelector('title')?.textContent || '').toLowerCase();
            if (t.includes('reply') || t.includes('balas') || t.includes('comment')) {
                const btn = svg.closest('[role="button"]') || svg.parentElement;
                if (btn) {
                    const txt = ((btn.getAttribute('aria-label') || '') + ' ' + (btn.innerText || '')).trim();
                    const num = txt.match(/(\d[\d,.]*)/);
                    if (num) { const val = parseInt(num[1].replace(/[,.]/g, '')) || 0; if (val > repliesCount) repliesCount = val; }
                }
            } else if (t.includes('like') || t.includes('suka') || t.includes('heart')) {
                const btn = svg.closest('[role="button"]') || svg.parentElement;
                if (btn) {
                    const txt = ((btn.getAttribute('aria-label') || '') + ' ' + (btn.innerText || '')).trim();
                    const num = txt.match(/(\d[\d,.]*)/);
                    if (num) { const val = parseInt(num[1].replace(/[,.]/g, '')) || 0; if (val > likesCount) likesCount = val; }
                }
            }
        });
        n.querySelectorAll('[role="button"], a, div').forEach(b => {
            const combined = ((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '')).toLowerCase();
            if (combined.includes('balas') || combined.includes('repl') || combined.includes('comment')) {
                const num = combined.match(/(\d[\d,.]*)/);
                if (num) { const val = parseInt(num[1].replace(/[,.]/g, '')) || 0; if (val > repliesCount) repliesCount = val; }
            } else if (combined.includes('like') || combined.includes('suka')) {
                const num = combined.match(/(\d[\d,.]*)/);
                if (num) { const val = parseInt(num[1].replace(/[,.]/g, '')) || 0; if (val > likesCount) likesCount = val; }
            }
        });
        out.push({ id, username, datetime: dt, text, likes: likesCount, repliesCount });
    }
    return out;
}
"""


async def scrape_posts_for_period(page, keyword, year, month, max_total_data=1000):

    after_date, before_date = get_month_date_range(year, month)
    encoded_q = urllib.parse.quote(keyword)
    search_url = f"{THREADS_BASE}/search?after_date={after_date}&before_date={before_date}&q={encoded_q}&serp_type=default"

    print(f"\n[SEARCH] Keyword: '{keyword}' | Filter: {after_date} s/d {before_date}")
    print(f"         URL: {search_url}")
    print(f"         Target kuota: maks {max_total_data} raw data (post+reply)")

    try:
        await page.goto(search_url, wait_until="commit", timeout=45000)
    except Exception as e:
        print(f"  [INFO] Navigasi: {e}")
    await page.wait_for_timeout(6000)

    posts_collected = []
    all_replies     = []
    seen_post_ids   = set()
    scroll_attempts = 0
    max_scroll      = 120
    no_new_streak   = 0

    while (len(posts_collected) + len(all_replies)) < max_total_data and scroll_attempts < max_scroll:
        links = await page.query_selector_all("a[href*='/post/']")
        candidate_urls = []
        for l in links:
            href = await l.get_attribute("href")
            if not href or "/media" in href:
                continue
            m = re.search(r"/@([\w.]+)/post/([A-Za-z0-9_\-]+)", href)
            if m:
                u, pid = m.group(1), m.group(2)
                if pid not in seen_post_ids:
                    candidate_urls.append((u, pid, href))


        if not candidate_urls:
            no_new_streak += 1
            if no_new_streak >= 6:
                print("  [SELESAI] Halaman Threads sudah mentok di paling bawah (tidak ada post baru).")
                break
        else:
            no_new_streak = 0

        target_reached = False
        for user, pid, href in candidate_urls:
            current_total = len(posts_collected) + len(all_replies)
            if current_total >= max_total_data:
                print(f"  [TARGET TERCAPAI] Kuota {max_total_data} raw data sudah terpenuhi ({len(posts_collected)} post + {len(all_replies)} reply)!")
                target_reached = True
                break

            if pid in seen_post_ids:
                continue

            full_url = href if href.startswith("http") else THREADS_BASE + href
            post_data, replies_data = await extract_single_post(page, full_url, pid, user, keyword)
            if post_data:
                seen_post_ids.add(pid)
                ct = post_data.get("created_time", "")


                posts_collected.append(post_data)
                all_replies.extend(replies_data)
                current_total = len(posts_collected) + len(all_replies)
                print(f"  [DATA #{current_total}/{max_total_data}] Post: {len(posts_collected)}, Reply: {len(all_replies)} | @{post_data['username']} ({ct[:10] if ct else 'No date'})")

                if current_total >= max_total_data:
                    print(f"  [TARGET TERCAPAI] Kuota {max_total_data} raw data telah tercapai!")
                    target_reached = True
                    break

        if target_reached:
            break

        scroll_attempts += 1
        if (len(posts_collected) + len(all_replies)) < max_total_data and scroll_attempts < max_scroll:
            print(f"  [Scroll #{scroll_attempts}] Menggulir ke bawah mencari post berikutnya...")
            await page.mouse.wheel(0, 2500)
            await page.wait_for_timeout(2500)

    total_data = len(posts_collected) + len(all_replies)
    print(f"  [OK] Periode {period_label(year, month)} selesai: {len(posts_collected)} post + {len(all_replies)} reply = {total_data} raw data.")
    return posts_collected, all_replies

    total_data = len(posts_collected) + len(all_replies)
    print(f"  [OK] Periode {period_label(year, month)} selesai: {len(posts_collected)} post + {len(all_replies)} reply = {total_data} raw data.")
    return posts_collected, all_replies


async def extract_single_post(page, permalink, post_id, username, keyword):
    scraped_at = now_str()
    post_page  = await page.context.new_page()
    try:
        await post_page.goto(permalink, wait_until="commit", timeout=30000)
        await post_page.wait_for_timeout(3000)

        main_container = None
        for sel in ['[data-pressable-container="true"]', 'article', 'div[role="article"]']:
            loc = post_page.locator(sel)
            if await loc.count() > 0:
                main_container = loc.first
                break

        text = ""
        if main_container:
            t_els = main_container.locator('span[dir="auto"], div[dir="auto"]')
            candidates = []
            for i in range(await t_els.count()):
                try:
                    t = clean_text(await t_els.nth(i).inner_text(timeout=1000))
                    if t and t != username and not t.startswith("@") and not re.match(
                        r"^\d+\s*(?:suka|like|balas|repl|repost|kutip|tayangan|view|jam|hari|detik|menit|m|h|d|w|s)$", t, re.I
                    ):
                        candidates.append(t)
                except Exception:
                    pass
            if candidates:
                text = max(candidates, key=len)
        if not text:
            try:
                meta = await post_page.locator('meta[property="og:description"]').get_attribute("content", timeout=2000)
                if meta:
                    text = clean_text(re.sub(r'^.*?: "(.*)\"$', r'\1', meta).strip('"').strip())
            except Exception:
                pass

        created_time = ""
        try:
            tl = main_container.locator("time") if main_container else post_page.locator("time")
            if await tl.count() > 0:
                raw_dt = await tl.first.get_attribute("datetime") or await tl.first.inner_text()
                created_time = parse_date(raw_dt or "")
        except Exception:
            pass

        replies_count = 0
        try:
            html = await post_page.content()
            m = re.search(r'"direct_reply_count":\s*(\d+)', html)
            if m:
                replies_count = int(m.group(1))
            else:
                svg_txt = await post_page.evaluate("""
                () => {
                    const svgs = document.querySelectorAll('svg');
                    for (const svg of svgs) {
                        let title = svg.getAttribute('title');
                        if (!title) { const t = svg.querySelector('title'); if (t) title = t.innerText; }
                        if (title && (title.toLowerCase() === 'comment' || title.toLowerCase() === 'balas' || title.toLowerCase() === 'reply')) {
                            const btn = svg.closest('[role="button"]') || svg.parentElement;
                            const txt = btn ? btn.innerText.trim() : '';
                            if (txt) return txt;
                        }
                    }
                    return null;
                }
                """)
                if svg_txt:
                    replies_count = int(parse_count(svg_txt))
        except Exception:
            pass

        replies_collected = await scrape_replies_dfs(
            page=post_page, post_id=post_id, post_username=username,
            max_depth=MAX_DEPTH, max_children=MAX_CHILDREN_PER_P, max_root_replies=MAX_REPLIES_PER_POST
        )

        post_data = {
            "post_id"         : post_id,
            "text"            : text,
            "username"        : username,
            "created_time"    : created_time,
            "permalink"       : permalink,
            "mention_username": extract_mentions(text),
            "replies"         : str(replies_count),
            "search_keyword"  : keyword,
            "keyword_category": KEYWORD_CATEGORY.get(keyword, "Core"),
            "is_relevant"     : "True",
            "scraped_at"      : scraped_at,
        }
        return post_data, replies_collected
    except Exception as e:
        print(f"    [WARN] Gagal ekstrak {permalink}: {e}")
        return None, []
    finally:
        await post_page.close()


async def scrape_replies_dfs(page, post_id, post_username, max_depth=5, max_children=10, max_root_replies=10):
    scraped_at = now_str()
    reply_rows = []
    seen_ids   = {post_id}

    print(f"    -> Scroll untuk load komentar D1...")
    for _ in range(4):
        await page.mouse.wheel(0, 1500)
        await page.wait_for_timeout(800)

    try:
        raw_items = await page.evaluate(JS_EXTRACT_CHILDREN)
    except Exception as e:
        print(f"    [WARN] JS gagal: {e}")
        raw_items = []

    candidate_comments = [it for it in raw_items if it.get("id") != post_id and it.get("text")]
    candidate_comments.sort(
        key=lambda x: (int(x.get("repliesCount", 0) or 0), int(x.get("likes", 0) or 0)),
        reverse=True
    )
    print(f"    -> {len(candidate_comments)} komentar D1. Ambil {min(max_root_replies, len(candidate_comments))} teratas.")

    async def dfs(item, parent_id, parent_uname, root_id, current_depth):
        rid = item.get("id")
        if not rid or rid in seen_ids or current_depth > max_depth:
            return
        seen_ids.add(rid)

        txt       = clean_text(item.get("text", ""))
        mentions  = extract_mentions(txt)
        created_t = parse_date(item.get("datetime", ""))
        r_replies = parse_count(str(item.get("repliesCount", 0)))
        link      = f"{THREADS_BASE}/@{item.get('username', '')}/post/{rid}"

        row = {
            "reply_id"         : rid,
            "post_id"          : post_id,
            "parent_id"        : parent_id,
            "root_comment_id"  : root_id,
            "depth"            : str(current_depth),
            "username"         : item.get("username", ""),
            "reply_to_username": parent_uname,
            "text"             : txt,
            "created_time"     : created_t,
            "replies"          : r_replies,
            "mention_username" : ", ".join(mentions) if mentions else "",
            "link"             : link,
            "scraped_at"       : scraped_at,
        }
        reply_rows.append(row)
        print(f"       [D{current_depth}] @{row['username']} -> @{row['reply_to_username']}: {txt[:50]}...")

        if current_depth < max_depth:
            sub_page = None
            try:
                sub_page = await page.context.new_page()
                await sub_page.goto(link, wait_until="domcontentloaded", timeout=20000)
                await sub_page.wait_for_timeout(2000)
                for _ in range(3):
                    await sub_page.mouse.wheel(0, 1200)
                    await sub_page.wait_for_timeout(700)
                sub_items = await sub_page.evaluate(JS_EXTRACT_CHILDREN)
                children = [
                    k for k in sub_items
                    if k.get("id") != rid and k.get("id") not in seen_ids and k.get("text")
                ]
                if children:
                    if not row.get("replies") or row.get("replies") == "0":
                        row["replies"] = str(len(children))
                    print(f"         -> {len(children)} sub-reply ditemukan di D{current_depth+1}")
                    for child in children[:max_children]:
                        await dfs(child, rid, item.get("username", ""), root_id, current_depth + 1)
                else:
                    print(f"         -> Leaf node (tidak ada sub-reply)")
            except Exception as e:
                print(f"       [WARN] Sub-page D{current_depth+1}: {e}")
            finally:
                if sub_page:
                    await sub_page.close()

    for c in candidate_comments[:max_root_replies]:
        print(f"\n    [DFS] @{c.get('username')} ({c.get('id')})")
        await dfs(c, post_id, post_username, c.get("id", ""), 1)
        print(f"    [DONE] Total reply: {len(reply_rows)}")

    return reply_rows


async def scrape_user_metadata(page, username):
    print(f"\n[USER] @{username}...")
    scraped_at = now_str()
    user_data = {
        "username": username, "display_name": "", "joined_date": "", "based_in": "",
        "is_verified_meta": "False", "bio": "", "followers_count": "0",
        "interests": "", "scraped_at": scraped_at,
    }
    user_page = await page.context.new_page()
    try:
        await user_page.goto(f"{THREADS_BASE}/@{username}", wait_until="commit", timeout=30000)
        await user_page.wait_for_timeout(3500)

        h1 = await user_page.query_selector("h1")
        if h1:
            user_data["display_name"] = (await h1.inner_text()).strip()

        if await user_page.query_selector("svg[aria-label*='erified'], svg[aria-label*='erifikasi']"):
            user_data["is_verified_meta"] = "True"

        page_text = await user_page.inner_text("body")
        fm = re.search(r"([\d.,]+\s*(?:rb|jt|k|m)?)\s*(?:pengikut|followers?)", page_text, re.IGNORECASE)
        if fm:
            user_data["followers_count"] = parse_count(fm.group(1))

        exclude_words = [
            "untuk anda","mengikuti","pengikut","followers","following","threads",
            "balasan","replies","media","reposts","kirim ulang","sorotan","highlights",
            "sebutan","mention","cari","search","pesan","messages","message","ikuti","follow"
        ]
        for bs in await user_page.query_selector_all("span[dir='auto']"):
            t = (await bs.inner_text()).strip()
            if (len(t) > 3 and t != user_data["display_name"] and t != username
                    and not any(w == t.lower() for w in exclude_words)
                    and "pengikut" not in t.lower() and "followers" not in t.lower()):
                user_data["bio"] = t
                break

        user_data = await extract_about_profile(user_page, user_data)
    except Exception as e:
        print(f"  [WARN] Gagal profil @{username}: {e}")
    finally:
        await user_page.close()
    print(f"  [OK] @{username} | F: {user_data['followers_count']} | J: {user_data['joined_date']} | B: {user_data['based_in']}")
    return user_data


async def extract_about_profile(page, user_data):
    try:
        more_btn = None
        for sel in [
            'div[aria-haspopup="dialog"] svg[title="More"]', 'div[aria-haspopup="dialog"]',
            'svg[title="More"]', "[aria-label='More']", "[aria-label='Lainnya']"
        ]:
            loc = page.locator(sel)
            if await loc.count() > 0:
                for i in range(await loc.count()):
                    el  = loc.nth(i)
                    box = await el.bounding_box()
                    if box and box["y"] < 350:
                        more_btn = el
                        break
                if more_btn:
                    break

        if more_btn:
            await more_btn.click()
            await page.wait_for_timeout(1500)
            for label in ["About this profile", "Tentang profil ini", "About", "Tentang"]:
                opt = page.locator(f"text='{label}'")
                if await opt.count() > 0:
                    await opt.first.click()
                    await page.wait_for_timeout(2000)
                    extracted = await page.evaluate(r"""
                    () => {
                        let joined = "", based = "";
                        const spans = Array.from(document.querySelectorAll('span'));
                        for (let i = 0; i < spans.length; i++) {
                            const txt = spans[i].innerText ? spans[i].innerText.trim().toLowerCase() : "";
                            if (txt === "bergabung" || txt === "joined" || txt === "date joined" || txt === "tanggal bergabung") {
                                for (let j = i + 1; j < Math.min(i + 5, spans.length); j++) {
                                    const val = spans[j].innerText ? spans[j].innerText.trim() : "";
                                    if (val && val.toLowerCase() !== txt && !val.toLowerCase().includes("tentang")) {
                                        const m = val.match(/([A-Za-z]+(?:\s+\d{1,2})?,?\s+\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4})/);
                                        joined = m ? m[1] : val; break;
                                    }
                                }
                            }
                            if (txt === "berlokasi di" || txt === "based in" || txt === "lokasi akun" || txt === "lokasi") {
                                for (let j = i + 1; j < Math.min(i + 5, spans.length); j++) {
                                    const val = spans[j].innerText ? spans[j].innerText.trim() : "";
                                    if (val && val.toLowerCase() !== txt) { based = val; break; }
                                }
                            }
                        }
                        return { joined, based, full_dialog_text: document.body.innerText };
                    }
                    """)
                    if extracted.get("joined"):
                        user_data["joined_date"] = extracted["joined"]
                    if extracted.get("based"):
                        user_data["based_in"] = extracted["based"]
                    if not user_data["joined_date"] or not user_data["based_in"]:
                        body = extracted.get("full_dialog_text", "")
                        if not user_data["joined_date"]:
                            jm = re.search(r"(?:Joined|Bergabung|Date joined|Tanggal bergabung)\s*[\n:]\s*([A-Za-z]+(?:\s+\d{1,2})?,?\s+\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4})", body, re.IGNORECASE)
                            if jm:
                                user_data["joined_date"] = jm.group(1).strip()
                        if not user_data["based_in"]:
                            bm = re.search(r"(?:Account based in|Akun berbasis di|Based in|Berlokasi di|Lokasi akun|Lokasi|Location)\s*[\n:]\s*([^\n\r·]+)", body, re.IGNORECASE)
                            if bm:
                                user_data["based_in"] = bm.group(1).strip()
                    close_btn = page.locator("[aria-label='Close'], [aria-label='Tutup']")
                    if await close_btn.count() > 0:
                        try:
                            await close_btn.first.click()
                            await page.wait_for_timeout(500)
                        except Exception:
                            pass
                    break
    except Exception as e:
        print(f"  [WARN] About profile: {e}")
    return user_data


def select_periods():
    print("\n" + "=" * 70)
    print("  PILIH PERIODE SCRAPING UNTUK HARI INI:")
    print("  [1] Juli 2026")
    print("  [2] Agustus 2026")
    print("  [3] September 2026")
    print("  [4] Oktober 2026")
    print("  [5] Semua Bulan Sekaligus (Juli - Oktober 2026)")
    print("=" * 70)
    choice = input("  >> Masukkan nomor pilihan [1/2/3/4/5] (default 1): ").strip()
    mapping = {
        "1": [(2026, 7)],
        "2": [(2026, 8)],
        "3": [(2026, 9)],
        "4": [(2026, 10)],
        "5": [(2026, 7), (2026, 8), (2026, 9), (2026, 10)],
    }
    label_map = {
        "1": "Juli 2026",
        "2": "Agustus 2026",
        "3": "September 2026",
        "4": "Oktober 2026",
        "5": "Semua Bulan (Juli - Oktober 2026)",
    }
    selected = mapping.get(choice, [(2026, 7)])
    print(f"  --> Target running hari ini: {label_map.get(choice, 'Juli 2026')}\n")
    return selected


async def main():
    ensure_output_dir()
    print("=" * 70)
    print(f"  SCRAPING THREADS.NET -- {NAMA_ORANG}")
    print(f"  Keywords : {', '.join(KEYWORDS)}")
    print(f"  Output   : {OUTPUT_DIR}/")
    print("=" * 70)

    selected_periods = select_periods()

    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=PROFILE_DIR, headless=False,
            args=["--start-maximized"], viewport=None,
            locale="id-ID", timezone_id="Asia/Jakarta",
        )
        page = context.pages[0] if context.pages else await context.new_page()

        print("\n[BROWSER] Membuka Threads.net...")
        try:
            await page.goto(THREADS_BASE, wait_until="commit", timeout=45000)
        except Exception:
            pass
        await page.wait_for_timeout(3000)

        print(f"\n[STATUS] URL: {page.url}")
        print("\n" + "=" * 70)
        print("  INSTRUKSI LOGIN:")
        print("  - Jika BELUM login, login sekarang di browser yang muncul.")
        print("  - Jika SUDAH login, langsung tekan ENTER.")
        print("=" * 70)
        input("\n  >> Tekan ENTER setelah login / berada di beranda Threads: ")

        grand_total_posts = grand_total_replies = 0

        for keyword in KEYWORDS:
            kw_slug = slug(keyword)
            print(f"\n{'='*70}")
            print(f"  KEYWORD: {keyword}")
            print(f"{'='*70}")

            for (year, month) in selected_periods:
                period     = period_label(year, month)
                post_file  = os.path.join(OUTPUT_DIR, f"RawPost_{kw_slug}_{period}.csv")
                reply_file = os.path.join(OUTPUT_DIR, f"RawReply_{kw_slug}_{period}.csv")

                print(f"\n  --- PERIODE: {period} (Target kuota: maks {MAX_TOTAL_DATA_PER_KW} raw data) ---")
                posts, all_replies = await scrape_posts_for_period(page, keyword, year, month, MAX_TOTAL_DATA_PER_KW)

                if posts:
                    save_to_csv(post_file, RAWPOST_HEADERS, posts)
                    grand_total_posts += len(posts)
                if all_replies:
                    save_to_csv(reply_file, RAWREPLY_HEADERS, all_replies)
                    grand_total_replies += len(all_replies)

                total_kw = len(posts) + len(all_replies)
                print(f"\n  Selesai {period} keyword '{keyword}': {len(posts)} post + {len(all_replies)} reply = {total_kw} data.")
                print("  [JEDA] 30 detik sebelum bulan berikutnya...")
                await asyncio.sleep(30)

            print(f"\n[JEDA] Keyword '{keyword}' selesai. Istirahat 60 detik sebelum keyword berikutnya...")
            await asyncio.sleep(60)

        print("\n" + "=" * 70)
        print(f"  SCRAPING {NAMA_ORANG} SELESAI HARI INI!")
        print(f"  Total Post Terkumpul  : {grand_total_posts}")
        print(f"  Total Reply Terkumpul : {grand_total_replies}")
        print(f"  Total Keseluruhan     : {grand_total_posts + grand_total_replies} raw data")
        print(f"  Disimpan di           : {OUTPUT_DIR}/")
        print("  Catatan: Metadata user akan di-scrape sekaligus di akhir via script terpisah.")
        print("=" * 70)
        input("\nTekan ENTER untuk menutup browser...")
        await context.close()


if __name__ == "__main__":
    asyncio.run(main())
