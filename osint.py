import os
import logging
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
import yt_dlp

# लॉगिंग सेटअप
logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)

# Render के Environment Variable से बोट टोकन लें
BOT_TOKEN = os.environ.get("BOT_TOKEN")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("नमस्ते! मुझे किसी भी YouTube वीडियो का लिंक भेजें। मैं आपको उसका टाइटल, डिस्क्रिप्शन, थंबनेल और वीडियो भेज दूँगा।")

async def handle_youtube_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = update.message.text.strip()
    
    # चेक करें कि लिंक YouTube का है या नहीं
    if "youtube.com" not in url and "youtu.be" not in url:
        await update.message.reply_text("कृपया एक सही YouTube वीडियो लिंक भेजें।")
        return

    status_msg = await update.message.reply_text("जानकारी निकाली जा रही है, कृपया प्रतीक्षा करें...")

    # वीडियो सेव करने के लिए अस्थायी फ़ाइल नाम
    output_file = f"video_{update.message.chat_id}.mp4"
    
    ydl_opts = {
        'format': 'best[filesize<50M]/best',  # टेलीग्राम बोट की 50MB लिमिट के कारण
        'outtmpl': output_file,
        'noplaylist': True,
        'quiet': True,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            # पहले जानकारी निकालें और वीडियो डाउनलोड करें
            info = ydl.extract_info(url, download=True)
            title = info.get('title', 'No Title')
            description = info.get('description', 'No Description')
            thumbnail = info.get('thumbnail', None)

            # डिस्क्रिप्शन बहुत बड़ा हो तो उसे छोटा करें (टेलीग्राम कैप्शन लिमिट: 1024 अक्षर)
            short_desc = description[:800] + "..." if len(description) > 800 else description
            caption = f"🎬 **टाइटल:** {title}\n\n📝 **डिस्क्रिप्शन:**\n{short_desc}"

        # 1. थंबनेल के साथ टाइटल और डिस्क्रिप्शन भेजें
        if thumbnail:
            await update.message.reply_photo(photo=thumbnail, caption=caption, parse_mode='Markdown')
        else:
            await update.message.reply_text(caption, parse_mode='Markdown')

        # 2. डाउनलोड किया गया वीडियो भेजें
        if os.path.exists(output_file):
            await status_msg.edit_text("वीडियो अपलोड किया जा रहा है...")
            with open(output_file, 'rb') as video:
                await update.message.reply_video(video=video, supports_streaming=True)
            
            # सर्वर की मेमोरी बचाने के लिए फ़ाइल डिलीट करें
            os.remove(output_file)
            await status_msg.delete()
        else:
            await status_msg.edit_text("वीडियो डाउनलोड नहीं हो सका (हो सकता है यह 50MB से बड़ा हो)।")

    except Exception as e:
        await status_msg.edit_text(f"कुछ गड़बड़ हो गई: {str(e)}")
        if os.path.exists(output_file):
            os.remove(output_file)

def main():
    if not BOT_TOKEN:
        print("Error: BOT_TOKEN environment variable सेट नहीं है!")
        return

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_youtube_link))

    print("बोट चल रहा है...")
    app.run_polling()

if __name__ == '__main__':
    main()
    