#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ربات فراسیاست — نسخه GitHub Actions (اجرای دوره‌ای)
خواندن پست‌های جدید کانال‌های مبدأ از t.me/s/، ترجمه به فارسی و انتشار در کانال مقصد.
این اسکریپت یک‌بار اجرا می‌شود و خارج می‌شود؛ زمان‌بندی با GitHub Actions است.

متغیرهای محیطی:
  BOT_TOKEN       توکن ربات (اجباری — از Secrets گیت‌هاب)
  TARGET_CHANNEL  کانال مقصد (پیش‌فرض: @Transpolitics)
  CHANNELS        لیست کانال‌های مبدأ با فاصله/کاما جدا (اختیاری)
  SKIP_EXISTING   در اولین اجرا پست‌های فعلی منتشر نشوند (پیش‌فرض: 1)
"""

import json
import os
import re
import sys
import tempfile
import time

import requests
from bs4 import BeautifulSoup
from deep_translator import GoogleTranslator

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
TARGET_CHANNEL = os.getenv("TARGET_CHANNEL", "").strip() or "@Transpolitics"
SKIP_EXISTING = (os.getenv("SKIP_EXISTING", "").strip() or "1") == "1"
STATE_FILE = os.getenv("STATE_FILE", "processed.json")
FOOTER = "🌐 فراسیاست\n🌐 @Transpolitics"
MAX_CAPTION = 1024
MAX_MEDIA_MB = 45

DEFAULT_CHANNELS = [
    "PSIR_current", "orftg", "entre_guerras", "IVDPandora",
    "giorgiobianchiphotojournalist", "uncut_news", "geo_grandmasters",
    "LiveUAMap", "OSINTdefender", "OSINTUpdates", "tabzlive", "thecradlemedia",
]

def get_channels():
    raw = os.getenv("CHANNELS", "")
    if raw.strip():
        return [c.strip().lstrip("@") for c in re.split(r"[\s,]+", raw) if c.strip()]
    return DEFAULT_CHANNELS

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
}
BOT_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
translator = GoogleTranslator(source="auto", target="fa")

# ---------------------------------------------------------------- state
def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                data = json.load(f)
            return {"seeded_channels": set(data.get("seeded_channels", [])),
                    "processed": set(data.get("processed", []))}
        except Exception as e:
            raise RuntimeError("Cannot read state file; stopping to avoid duplicates") from e
    raise RuntimeError("State file missing; stopping to avoid duplicates")

def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"seeded_channels": sorted(state["seeded_channels"]),
                   "processed": sorted(state["processed"])},
                  f, ensure_ascii=False, indent=1)

# ---------------------------------------------------------------- scraper
def fetch_channel(username):
    try:
        r = requests.get(f"https://t.me/s/{username}", headers=HEADERS, timeout=30)
        if r.status_code != 200:
            print(f"[{username}] HTTP {r.status_code}")
            return None
        posts = parse_posts(r.text)
        if not posts:
            print(f"[{username}] no posts found; channel may be unavailable")
            return None
        return posts
    except Exception as e:
        print(f"[{username}] fetch error: {e}")
        return None

def parse_posts(html):
    soup = BeautifulSoup(html, "html.parser")
    posts = []
    for node in soup.select("div.tgme_widget_message[data-post]"):
        classes = node.get("class") or []
        if "tgme_widget_message_service" in classes:
            continue
        try:
            pid = int(node["data-post"].split("/")[-1])
        except Exception:
            continue

        text_el = node.select_one("div.tgme_widget_message_text")
        text = ""
        if text_el:
            for br in text_el.find_all("br"):
                br.replace_with("\n")
            text = text_el.get_text("").strip()

        media_url = media_type = None
        photo = node.select_one("a.tgme_widget_message_photo_wrap")
        if photo:
            m = re.search(r"url\(['\"]?(.*?)['\"]?\)", photo.get("style", ""))
            if m:
                media_url, media_type = m.group(1), "photo"
        if not media_url:
            video = node.select_one("video")
            if video:
                src = video.get("src")
                if not src:
                    s = video.find("source")
                    src = s.get("src") if s else None
                if src:
                    media_url, media_type = src, "video"
        if not media_url:
            doc = node.select_one("a.tgme_widget_message_document_wrap")
            if doc and doc.get("href"):
                media_url, media_type = doc["href"], "file"

        posts.append({"id": pid, "text": text,
                      "media_url": media_url, "media_type": media_type})
    return posts

# ---------------------------------------------------------------- translation
def chunk_text(text, max_len=2500):
    chunks, buf = [], ""
    for para in text.split("\n"):
        para = para.strip()
        if not para:
            continue
        if len(para) > max_len:
            if buf:
                chunks.append(buf)
                buf = ""
            cur = ""
            for sent in re.split(r"(?<=[.!?؟…])\s+", para):
                if len(cur) + len(sent) + 1 > max_len:
                    if cur:
                        chunks.append(cur)
                    while len(sent) > max_len:
                        chunks.append(sent[:max_len])
                        sent = sent[max_len:]
                    cur = sent
                else:
                    cur = (cur + " " + sent).strip()
            if cur:
                chunks.append(cur)
            continue
        if buf and len(buf) + len(para) + 1 > max_len:
            chunks.append(buf)
            buf = para
        else:
            buf = (buf + "\n" + para).strip()
    if buf:
        chunks.append(buf)
    return chunks

def translate_text(text):
    if not text.strip():
        return ""
    chunks = chunk_text(text)
    out = []
    for i, ch in enumerate(chunks):
        res = None
        for attempt in range(3):
            try:
                res = translator.translate(ch)
                if res:
                    break
            except Exception as e:
                print(f"translate retry {attempt + 1}: {e}")
                time.sleep(2 * (attempt + 1))
        if not res:
            print("Translation failed; will retry later")
            return None
        out.append(res)
        if i < len(chunks) - 1:
            time.sleep(0.2)
    return "\n\n".join(out)

# ---------------------------------------------------------------- telegram bot api
def api_post(method, data=None, file_paths=None, retries=4):
    for _ in range(retries):
        files = None
        if file_paths:
            files = {k: open(v, "rb") for k, v in file_paths.items()}
        try:
            r = requests.post(f"{BOT_API}/{method}", data=data or {},
                              files=files, timeout=180)
        except Exception as e:
            print(f"Telegram network error: {type(e).__name__}")
            time.sleep(3)
            continue
        finally:
            if files:
                for f in files.values():
                    try:
                        f.close()
                    except Exception:
                        pass
        try:
            j = r.json()
        except Exception:
            time.sleep(3)
            continue
        if j.get("ok"):
            return j["result"]
        desc = j.get("description", "")
        print(f"telegram error in {method}: {desc}")
        m = re.search(r"retry after (\d+)", desc, re.I)
        if m:
            time.sleep(int(m.group(1)) + 1)
            continue
        time.sleep(2)
    return None

def send_text(body):
    return api_post("sendMessage", {"chat_id": TARGET_CHANNEL, "text": body})

def send_media(kind, path, caption):
    method_map = {
        "photo": ("sendPhoto", "photo"),
        "video": ("sendVideo", "video"),
        "file": ("sendDocument", "document"),
    }
    method, field = method_map[kind]
    data = {"chat_id": TARGET_CHANNEL}
    if caption and len(caption) <= MAX_CAPTION:
        data["caption"] = caption
    return api_post(method, data, {field: path})

# ---------------------------------------------------------------- media download
def download_media(url, media_type):
    ext = os.path.splitext(url.split("?")[0])[1].lstrip(".").lower()
    if not ext:
        ext = "jpg" if media_type == "photo" else ("mp4" if media_type == "video" else "bin")
    fd, path = tempfile.mkstemp(suffix=f".{ext}", prefix="tp_")
    os.close(fd)
    try:
        with requests.get(url, headers=HEADERS, stream=True, timeout=120) as r:
            if r.status_code != 200:
                os.remove(path)
                return None
            size = 0
            with open(path, "wb") as f:
                for chunk in r.iter_content(8192):
                    size += len(chunk)
                    if size > MAX_MEDIA_MB * 1024 * 1024:
                        raise ValueError("media exceeds 45 MB")
                    f.write(chunk)
    except Exception as e:
        print(f"download error: {e}")
        if os.path.exists(path):
            os.remove(path)
        return None
    if os.path.getsize(path) > MAX_MEDIA_MB * 1024 * 1024:
        os.remove(path)
        return None
    return path

# ---------------------------------------------------------------- main
def build_body(translated, source):
    parts = []
    if translated:
        parts.append(translated)
    parts.append(f"🔗 منبع: {source}")
    parts.append(FOOTER)
    return "\n\n".join(parts)

def process_post(username, post):
    translated = translate_text(post["text"])
    if translated is None:
        print(f"Translation failed; will retry later: {username}/{post['id']}")
        return False
    source = f"https://t.me/{username}/{post['id']}"
    body = build_body(translated, source)
    # Keep all messages below Telegram's 4096-character limit, with footer on each.
    if len(body) > 3900:
        bodies = [build_body(chunk, source) for chunk in chunk_text(translated, 3400)]
    else:
        bodies = [body]
    if post["media_url"]:
        tmp = download_media(post["media_url"], post["media_type"])
        if tmp:
            try:
                if len(bodies) == 1 and len(body) <= MAX_CAPTION:
                    return send_media(post["media_type"], tmp, body) is not None
                if send_media(post["media_type"], tmp, None) is None:
                    return False
            finally:
                os.remove(tmp)
        else:
            print(f"[{username}] media unavailable; posting text only")
    return all(send_text(part) is not None for part in bodies)

def main():
    if not BOT_TOKEN:
        print("ERROR: BOT_TOKEN secret is not set")
        sys.exit(1)
    # Verify credentials before seeding the state.
    if api_post("getMe") is None:
        print("ERROR: Could not validate bot token")
        sys.exit(1)
    state = load_state()
    published = 0
    errors = 0
    for username in get_channels():
        posts = fetch_channel(username)
        if posts is None:
            errors += 1
            continue
        if username not in state["seeded_channels"]:
            if SKIP_EXISTING:
                state["processed"].update(f"{username}/{post['id']}" for post in posts)
                state["seeded_channels"].add(username)
                save_state(state)
                print(f"seeded: {username} ({len(posts)} posts skipped)")
                continue
            state["seeded_channels"].add(username)
        for post in posts:
            key = f"{username}/{post['id']}"
            if key in state["processed"]:
                continue
            if process_post(username, post):
                state["processed"].add(key)
                save_state(state)
                published += 1
                print(f"published: {key}")
            else:
                print(f"FAILED: {key}")
                errors += 1
        save_state(state)
    print(f"done. published={published}, errors={errors}")
    if errors:
        sys.exit(1)

if __name__ == "__main__":
    main()
