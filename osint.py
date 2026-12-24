import html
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


def fetch_yt_info(url: str) -> dict:
    vid = extract_video_id(url)
    watch_url = f"https://www.youtube.com/watch?v={vid}" if vid else url

    title = None
    author = None
    description = None

    # 1. oEmbed (title + channel)
    try:
        r = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": watch_url, "format": "json"},
            timeout=12,
        )
        if r.status_code == 200:
            data = r.json()
            title = data.get("title")
            author = data.get("author_name")
    except Exception:
        pass

    # 2. Watch page meta description fallback
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        r = requests.get(watch_url, headers=headers, timeout=12)
        if r.status_code == 200:
            text = r.text
            if not title:
                m = re.search(r'<meta\s+name="title"\s+content="([^"]*)"', text)
                if m:
                    title = html.unescape(m.group(1))
            m_desc = re.search(
                r'<meta\s+(?:name="description"|property="og:description")\s+content="([^"]*)"',
                text,
            )
            if m_desc:
                description = html.unescape(m_desc.group(1)).strip()
    except Exception:
        pass

    if not description:
        description = f"Channel: {author}" if author else "Description not available."

    thumb = f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg" if vid else None
    if vid:
        try:
            check = requests.head(thumb, timeout=8)
            if check.status_code != 200:
                thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        except Exception:
            thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

    return {
        "title": title or (vid or "Untitled"),
        "description": description,
        "thumbnail": thumb,
    }


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Send me any YouTube link and I will reply with its Title, Description, and Thumbnail."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.message.text or "").strip()
    match = YT_REGEX.search(text)
    if not match:
        await update.message.reply_text("Please send a valid YouTube link.")
        return

    url = match.group(1)
    await update.message.reply_text("Fetching details...")

    info = fetch_yt_info(url)
    desc = info["description"]
    if len(desc) > 700:
        desc = desc[:700] + "..."

    caption = f"Title: {info['title']}\n\nDescription:\n{desc}"

    if info["thumbnail"]:
        try:
            await update.message.reply_photo(photo=info["thumbnail"], caption=caption[:1024])
            return
        except Exception:
            pass

    await update.message.reply_text(caption[:4096])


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
    
