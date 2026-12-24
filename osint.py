import html
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import requests
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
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
        for prefix in ("/shorts/", "/embed/", "/v/"):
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


def fetch_yt_metadata(url: str) -> dict:
    vid = extract_video_id(url)
    watch_url = f"https://www.youtube.com/watch?v={vid}" if vid else url

    title = None
    author = None
    description = None

    # 1. oEmbed API
    try:
        r = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": watch_url, "format": "json"},
            timeout=12,
        )
        if r.status_code == 200:
            data = r.json()
            title = (data.get("title") or "").strip() or None
            author = (data.get("author_name") or "").strip() or None
    except Exception:
        pass

    # 2. Watch page HTML (ytInitialPlayerResponse + meta tags)
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        }
        r = requests.get(watch_url, headers=headers, timeout=15)
        if r.status_code == 200:
            text = r.text

            m_player = re.search(r"ytInitialPlayerResponse\s*=\s*(\{.+?\});", text)
            if m_player:
                try:
                    pdata = json.loads(m_player.group(1))
                    vdetails = pdata.get("videoDetails") or {}
                    if vdetails.get("title"):
                        title = vdetails["title"].strip()
                    if vdetails.get("author"):
                        author = vdetails["author"].strip()
                    if vdetails.get("shortDescription"):
                        description = vdetails["shortDescription"].strip()
                except Exception:
                    pass

            if not title:
                m_t = re.search(r'<meta\s+name="title"\s+content="([^"]*)"', text)
                if m_t:
                    title = html.unescape(m_t.group(1)).strip()

            if not description:
                m_d = re.search(
                    r'<meta\s+(?:name="description"|property="og:description")\s+content="([^"]*)"',
                    text,
                )
                if m_d:
                    description = html.unescape(m_d.group(1)).strip()
    except Exception:
        pass

    if not title:
        title = vid or "Untitled"

    if not description:
        description = f"Channel: {author}" if author else "Description not available."
    elif author and f"Channel: {author}" not in description:
        description = f"{description}\n\nChannel: {author}"

    thumb = pick_best_thumbnail(vid)
    return {
        "title": title,
        "description": description,
        "thumbnail": thumb,
    }


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Send me any YouTube link and I will reply with its Full HD Thumbnail, Title, and Description."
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
    title = meta["title"]
    desc = meta["description"]

    caption = f"Title: {title}\n\nDescription:\n{desc}"
    if len(caption) > 1024:
        caption = caption[:1020] + "..."

    if meta["thumbnail"]:
        try:
            await update.message.reply_photo(photo=meta["thumbnail"], caption=caption)
            # अगर description लंबा था तो पूरा text अलग से भी भेज दो
            if len(desc) > 750:
                await update.message.reply_text(f"Full Description:\n{desc[:4000]}")
            return
        except Exception:
            pass

    await update.message.reply_text(f"Title: {title}\n\nDescription:\n{desc[:4000]}")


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
    
