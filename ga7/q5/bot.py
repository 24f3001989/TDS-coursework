from getpass import getpass
from telegram.ext import Application, CommandHandler, MessageHandler, filters


async def start(update, context):
    await update.message.reply_text(
        "Hello! I'm your TDS Assistant 🤖"
    )


async def help_command(update, context):
    await update.message.reply_text(
        "/start - Start bot\n"
        "/help - Show commands\n"
        "/sum 10 20 30 - Calculate sum"
    )


async def calculate(update, context):
    try:
        numbers = list(map(float, context.args))
        await update.message.reply_text(f"Sum: {sum(numbers):g}")
    except ValueError:
        await update.message.reply_text("Usage: /sum 10 20 30")


async def echo(update, context):
    await update.message.reply_text(
        f"You said: {update.message.text}"
    )


if __name__ == "__main__":
    token = getpass("Enter bot token: ")

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("sum", calculate))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, echo))

    app.run_polling()
