import base64
import os
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import requests
import yt_dlp
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
PORT = int(os.environ.get("PORT", "10000"))
MAX_BYTES = 50 * 1024 * 1024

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


def write_cookies_if_present() -> str | None:
    b64 = os.environ.get("YTDLP_COOKIES_B64", "").strip()
    if not b64:
        return None
    try:
        raw = base64.b64decode(b64)
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".txt")
        tmp.write(raw)
        tmp.close()
        return tmp.name
    except Exception:
        return None


def fetch_oembed_fallback(url: str) -> dict | None:
    try:
        r = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": url, "format": "json"},
            timeout=15,
        )
        if r.status_code != 200:
            return None
        data = r.json()
        vid = extract_video_id(url)
        thumb = data.get("thumbnail_url") or (
            f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else None
        )
        return {
            "title": data.get("title") or "Untitled",
            "description": f"Channel: {data.get('author_name', 'Unknown')}",
            "thumbnail": thumb,
        }
    except Exception:
        return None


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Hello! Send me any YouTube link and I will send its title, description, thumbnail, and video."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.message.text or "").strip()
    match = YT_REGEX.search(text)
    if not match:
        await update.message.reply_text("Please send a valid YouTube video link.")
        return

    url = match.group(1)
    await update.message.reply_text("Fetching video details...")

    cookie_path = write_cookies_if_present()
    tmpdir = tempfile.mkdtemp(prefix="yt_")

    ydl_opts = {
        "outtmpl": os.path.join(tmpdir, "%(id)s.%(ext)s"),
        "format": "mp4[filesize<50M]/best[filesize<50M]/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    if cookie_path:
        ydl_opts["cookiefile"] = cookie_path

    info = None
    video_path = None
    yt_error = None

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info:
                prepared = ydl.prepare_filename(info)
                if os.path.exists(prepared):
                    video_path = prepared
                else:
                    vid = info.get("id", "")
                    for f in os.listdir(tmpdir):
                        if f.startswith(vid):
                            video_path = os.path.join(tmpdir, f)
                            break
    except Exception as e:
        yt_error = str(e)

    try:
        if info:
            title = info.get("title") or "Untitled"
            desc = (info.get("description") or "").strip()
            desc_short = (desc[:800] + "...") if len(desc) > 800 else (desc or "No description.")
            thumb_url = info.get("thumbnail")

            caption = f"Title: {title}\n\nDescription:\n{desc_short}"
            if thumb_url:
                try:
                    await update.message.reply_photo(photo=thumb_url, caption=caption[:1024])
                except Exception:
                    await update.message.reply_text(caption[:4096])
            else:
                await update.message.reply_text(caption[:4096])

            if video_path and os.path.exists(video_path):
                size = os.path.getsize(video_path)
                if size <= MAX_BYTES:
                    with open(video_path, "rb") as vf:
                        await update.message.reply_video(video=vf, supports_streaming=True)
                else:
                    await update.message.reply_text("Video is larger than 50 MB, so it cannot be sent via Bot API.")
            else:
                await update.message.reply_text("Video file could not be downloaded.")
            return

        fallback = fetch_oembed_fallback(url)
        if fallback:
            msg = (
                f"Title: {fallback['title']}\n\n"
                f"Description:\n{fallback['description']}\n\n"
                "Note: YouTube blocked direct video download on this server (Sign-in / bot check required)."
            )
            if fallback.get("thumbnail"):
                try:
                    await update.message.reply_photo(photo=fallback["thumbnail"], caption=msg[:1024])
                except Exception:
                    await update.message.reply_text(msg[:4096])
            else:
                await update.message.reply_text(msg[:4096])
        else:
            short_err = (yt_error or "Unknown error")[:300]
            await update.message.reply_text(f"Error: {short_err}")
    finally:
        if cookie_path and os.path.exists(cookie_path):
            try:
                os.remove(cookie_path)
            except OSError:
                pass
        for f in os.listdir(tmpdir):
            try:
                os.remove(os.path.join(tmpdir, f))
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass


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
    
