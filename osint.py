import base64
import html
import os
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import requests
import yt_dlp
from telegram import Update
from telegram.constants import ParseMode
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
        for prefix in ("/shorts/", "/embed/", "/v/", "/live/"):
            if parsed.path.startswith(prefix):
                return parsed.path[len(prefix) :].split("/")[0] or None
    return None


def pick_max_thumbnail(vid: str | None) -> str | None:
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
                size = int(r.headers.get("Content-Length") or 0)
                if size == 0 or size > 2000:
                    return url
        except Exception:
            continue
    return candidates[-1]


def fetch_title_oembed(vid: str | None, fallback_url: str) -> str:
    watch_url = f"https://www.youtube.com/watch?v={vid}" if vid else fallback_url
    try:
        r = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": watch_url, "format": "json"},
            timeout=10,
        )
        if r.status_code == 200:
            title = (r.json().get("title") or "").strip()
            if title:
                return title
    except Exception:
        pass
    return vid or "Untitled"


def write_cookies_file() -> str | None:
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


def download_video_ytdlp(url: str, tmpdir: str, cookie_path: str | None) -> tuple[str | None, str | None, str | None]:
    ydl_opts = {
        "outtmpl": os.path.join(tmpdir, "%(id)s.%(ext)s"),
        "format": "best[ext=mp4][filesize<50M]/best[filesize<50M]/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    if cookie_path:
        ydl_opts["cookiefile"] = cookie_path

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = (info.get("title") or "").strip() if info else None
            video_path = None
            if info:
                prepared = ydl.prepare_filename(info)
                if os.path.exists(prepared):
                    video_path = prepared
                else:
                    vid = info.get("id", "")
                    for fname in os.listdir(tmpdir):
                        if fname.startswith(vid):
                            video_path = os.path.join(tmpdir, fname)
                            break
            return title, video_path, None
    except Exception as e:
        return None, None, str(e)


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Send me any YouTube link and I will reply with its Max Quality Thumbnail, copyable Title, and Video."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.message.text or "").strip()
    match = YT_REGEX.search(text)
    if not match:
        await update.message.reply_text("Please send a valid YouTube link.")
        return

    url = match.group(1)
    vid = extract_video_id(url)
    await update.message.reply_text("Fetching thumbnail and video...")

    thumb_url = pick_max_thumbnail(vid)
    cookie_path = write_cookies_file()
    tmpdir = tempfile.mkdtemp(prefix="yt_")

    try:
        yt_title, video_path, err = download_video_ytdlp(url, tmpdir, cookie_path)
        title = yt_title or fetch_title_oembed(vid, url)
        title_esc = html.escape(title)

        if thumb_url:
            try:
                await update.message.reply_photo(
                    photo=thumb_url,
                    caption=f"<b>Title:</b> <code>{title_esc}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                await update.message.reply_text(
                    f"<b>Title:</b> <code>{title_esc}</code>",
                    parse_mode=ParseMode.HTML,
                )
        else:
            await update.message.reply_text(
                f"<b>Title:</b> <code>{title_esc}</code>",
                parse_mode=ParseMode.HTML,
            )

        if video_path and os.path.exists(video_path):
            size = os.path.getsize(video_path)
            if size <= MAX_BYTES:
                with open(video_path, "rb") as vf:
                    await update.message.reply_video(
                        video=vf,
                        caption=f"<code>{title_esc}</code>",
                        parse_mode=ParseMode.HTML,
                        supports_streaming=True,
                    )
            else:
                await update.message.reply_text("Video is larger than 50 MB (Bot API limit).")
        else:
            reason = "YouTube sign-in / bot check blocked server download." if err and "sign in" in err.lower() else "Video download failed on this server."
            await update.message.reply_text(reason)
    finally:
        if cookie_path and os.path.exists(cookie_path):
            try:
                os.remove(cookie_path)
            except OSError:
                pass
        for fname in os.listdir(tmpdir):
            try:
                os.remove(os.path.join(tmpdir, fname))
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
    
