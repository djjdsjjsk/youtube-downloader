import html
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import requests
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
PORT = int(os.environ.get("PORT", "10000"))

YT_REGEX = re.compile(r"(https?://(?:www\.|m\.)?(?:youtube\.com|youtu\.be)/\S+)")


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def start_health_server() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def extract_video_id(url: str) -> str | None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/")[0]
        return vid or None
    if "youtube.com" in host:
        if parsed.path == "/watch":
            return parse_qs(parsed.query).get("v", [None])[0]
        for prefix in ("/shorts/", "/embed/", "/v/", "/live/"):
            if parsed.path.startswith(prefix):
                return parsed.path[len(prefix) :].split("/")[0] or None
    return None


def pick_best_thumbnail(vid: str | None) -> str | None:
    if not vid:
        return None
    candidates = [
        f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg",
        f"https://i.ytimg.com/vi/{vid}/sddefault.jpg",
        f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
    ]
    for url in candidates:
        try:
            r = requests.get(url, stream=True, timeout=8)
            if r.status_code == 200:
                content_len = int(r.headers.get("Content-Length") or 0)
                if content_len == 0 or content_len > 2000:
                    return url
        except Exception:
            continue
    return candidates[-1]


def extract_json_after(text: str, marker: str) -> dict | None:
    idx = text.find(marker)
    if idx == -1:
        return None
    start = text.find("{", idx)
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except Exception:
                        return None
    return None


def fetch_from_data_api(vid: str) -> tuple[str | None, str | None]:
    if not YOUTUBE_API_KEY:
        return None, None
    try:
        r = requests.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "snippet", "id": vid, "key": YOUTUBE_API_KEY},
            timeout=12,
        )
        if r.status_code == 200:
            items = r.json().get("items") or []
            if items:
                snippet = items[0].get("snippet") or {}
                title = (snippet.get("title") or "").strip() or None
                desc = (snippet.get("description") or "").strip() or None
                return title, desc
    except Exception:
        pass
    return None, None


def fetch_from_innertube(vid: str) -> tuple[str | None, str | None]:
    try:
        r = requests.post(
            "https://www.youtube.com/youtubei/v1/player",
            params={"prettyPrint": "false"},
            json={
                "context": {
                    "client": {
                        "clientName": "ANDROID",
                        "clientVersion": "19.29.37",
                        "androidSdkVersion": 34,
                        "hl": "en",
                        "gl": "US",
                    }
                },
                "videoId": vid,
            },
            headers={"User-Agent": "com.google.android.youtube/19.29.37 (Linux; U; Android 14)"},
            timeout=15,
        )
        if r.status_code == 200:
            data = r.json()
            vd = data.get("videoDetails") or {}
            title = (vd.get("title") or "").strip() or None
            desc = (vd.get("shortDescription") or "").strip() or None
            return title, desc
    except Exception:
        pass
    return None, None


def fetch_from_html(vid: str) -> tuple[str | None, str | None]:
    title = None
    desc = None
    urls = [
        f"https://m.youtube.com/watch?v={vid}&hl=en",
        f"https://www.youtube.com/watch?v={vid}&hl=en",
    ]
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
        "Cookie": "CONSENT=YES+cb.20210328-17-p0.en+FX+417; SOCS=CAESEwgDEgk0ODE3Nzk3MosSGQoAMAFIAWICaen",
    }
    for u in urls:
        try:
            r = requests.get(u, headers=headers, timeout=15)
            if r.status_code != 200:
                continue
            text = r.text

            pdata = extract_json_after(text, "ytInitialPlayerResponse")
            if pdata:
                vd = pdata.get("videoDetails") or {}
                if not title and vd.get("title"):
                    title = str(vd["title"]).strip()
                if not desc and vd.get("shortDescription"):
                    desc = str(vd["shortDescription"]).strip()

            if not desc:
                m = re.search(r'"shortDescription"\s*:\s*"((?:\\.|[^"\\])*)"', text)
                if m:
                    try:
                        desc = json.loads(f'"{m.group(1)}"').strip()
                    except Exception:
                        pass

            if not desc:
                m = re.search(
                    r'<meta\s+(?:name="description"|property="og:description")\s+content="([^"]*)"',
                    text,
                )
                if m:
                    desc = html.unescape(m.group(1)).strip()

            if not title:
                m = re.search(r'<meta\s+name="title"\s+content="([^"]*)"', text)
                if m:
                    title = html.unescape(m.group(1)).strip()

            if title and desc:
                break
        except Exception:
            continue
    return title, desc


def fetch_yt_metadata(url: str) -> dict:
    vid = extract_video_id(url)
    title = None
    description = None

    if vid:
        title, description = fetch_from_data_api(vid)

        if not title or not description:
            it_title, it_desc = fetch_from_innertube(vid)
            title = title or it_title
            description = description or it_desc

        if not title or not description:
            h_title, h_desc = fetch_from_html(vid)
            title = title or h_title
            description = description or h_desc

        if not title:
            try:
                r = requests.get(
                    "https://www.youtube.com/oembed",
                    params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
                    timeout=10,
                )
                if r.status_code == 200:
                    title = (r.json().get("title") or "").strip() or None
            except Exception:
                pass

    return {
        "title": title or (vid or "Untitled"),
        "description": description or "Description not available.",
        "thumbnail": pick_best_thumbnail(vid),
    }


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Send me any YouTube link and I will reply with its Full HD Thumbnail, copyable Title, and Description."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.message.text or "").strip()
    match = YT_REGEX.search(text)
    if not match:
        await update.message.reply_text("Please send a valid YouTube link.")
        return

    url = match.group(1)
    await update.message.reply_text("Fetching details...")

    meta = fetch_yt_metadata(url)
    title_esc = html.escape(meta["title"])
    desc_raw = meta["description"]

    prefix = f"<b>Title:</b> <code>{title_esc}</code>\n\n<b>Description:</b>\n"
    avail = max(80, 1024 - len(prefix) - 10)
    desc_cap = desc_raw if len(desc_raw) <= avail else (desc_raw[:avail] + "...")
    caption = prefix + html.escape(desc_cap)

    if meta["thumbnail"]:
        try:
            await update.message.reply_photo(
                photo=meta["thumbnail"],
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
            if len(desc_raw) > avail:
                for i in range(0, len(desc_raw), 3800):
                    chunk = html.escape(desc_raw[i : i + 3800])
                    await update.message.reply_text(f"<b>Description:</b>\n{chunk}", parse_mode=ParseMode.HTML)
            return
        except Exception:
            pass

    await update.message.reply_text(
        f"<b>Title:</b> <code>{title_esc}</code>\n\n<b>Description:</b>\n{html.escape(desc_raw[:3800])}",
        parse_mode=ParseMode.HTML,
    )


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing.")
    start_health_server()
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
    
