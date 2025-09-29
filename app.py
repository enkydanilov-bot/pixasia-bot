# Telegram AI Image Bot with Paid Credits (Replicate + Crypto Pay)
# ---------------------------------------------------------------
# ✨ What it does:
# 1) /start   — welcome & show balance
# 2) /buy     — create Crypto Pay invoice (USDT) to buy credits
# 3) /generate <text> — generate image via Replicate (FLUX schnell)
# 4) /balance — show remaining credits
# 5) "Check payment" button — refresh invoice status and credit the user
#
# ⚙️ Required secrets (environment variables):
# - TELEGRAM_BOT_TOKEN      — from @BotFather
# - REPLICATE_API_TOKEN     — from replicate.com (API tokens)
# - CRYPTO_PAY_API_TOKEN    — from @CryptoBot → Crypto Pay API
#
# 📦 Required packages (add to requirements.txt):
# python-telegram-bot==20.7
# requests==2.31.0
#
# 📝 Notes:
# - MVP uses polling (no webhooks) to keep it simple.
# - Payments: we create an invoice via Crypto Pay API and manually check
#   status with a button. You can later add a webhook for auto-crediting.
# - Storage: simple JSON file db.json in the working directory.
# - Basic prompt moderation via BAN_WORDS — extend as needed.

import os
import json
import logging
import time
from typing import Dict, Any, Optional

import requests
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    ContextTypes
)

# -------------------- Config --------------------
DB_FILE = "db.json"

# Credit packs: key -> {name, credits, amount, asset}
PACKS: Dict[str, Dict[str, Any]] = {
    "p50":  {"name": "50 credits",  "credits": 50,  "amount": 2.0,  "asset": "USDT"},
    "p200": {"name": "200 credits", "credits": 200, "amount": 6.0,  "asset": "USDT"},
    "p500": {"name": "500 credits", "credits": 500, "amount": 12.0, "asset": "USDT"},
}

TELEGRAM_BOT_TOKEN   = os.environ.get("TELEGRAM_BOT_TOKEN", "")
REPLICATE_API_TOKEN  = os.environ.get("REPLICATE_API_TOKEN", "")
CRYPTO_PAY_API_TOKEN = os.environ.get("CRYPTO_PAY_API_TOKEN", "")

REPLICATE_PREDICTIONS_URL = "https://api.replicate.com/v1/predictions"
REPLICATE_MODEL = "black-forest-labs/flux-schnell"  # FLUX.1 [schnell]

CRYPTO_PAY_BASE = "https://pay.crypt.bot/api"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# -------------------- Simple JSON DB --------------------
def load_db() -> Dict[str, Any]:
    if not os.path.exists(DB_FILE):
        return {"users": {}, "invoices": {}}
    with open(DB_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_db(db: Dict[str, Any]) -> None:
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)


def get_user(db: Dict[str, Any], user_id: int) -> Dict[str, Any]:
    users = db.setdefault("users", {})
    u = users.setdefault(str(user_id), {"credits": 3})  # 3 free credits on first run
    return u

# -------------------- Prompt moderation --------------------
BAN_WORDS = [
    "blood", "gore", "violence", "weapon", "nude", "nsfw", "guts",
]


def safe_prompt(prompt: str) -> str:
    p = prompt.strip()
    for w in BAN_WORDS:
        if w.lower() in p.lower():
            p = p.replace(w, "*")
    return p

# -------------------- Replicate: image generation --------------------
def generate_image_with_replicate(prompt: str) -> Optional[str]:
    """
    Returns the URL of a generated image (str) or None if failed.
    Uses async job polling via Replicate predictions endpoint.
    """
    headers = {
        "Authorization": f"Token {REPLICATE_API_TOKEN}",
        "Content-Type": "application/json",
    }
    data = {
        "model": REPLICATE_MODEL,
        "input": {
            "prompt": prompt,
            # You can tune params here if needed, e.g.:
            # "width": 768, "height": 768,
            # "num_inference_steps": 4
        }
    }
    try:
        r = requests.post(REPLICATE_PREDICTIONS_URL, headers=headers, json=data, timeout=30)
        r.raise_for_status()
        pred = r.json()
        get_url = pred.get("urls", {}).get("get")
        if not get_url:
            return None
        # poll status
        for _ in range(60):
            rr = requests.get(get_url, headers=headers, timeout=30)
            jj = rr.json()
            st = jj.get("status")
            if st == "succeeded":
                out = jj.get("output")
                if isinstance(out, list) and out:
                    return out[0]
                if isinstance(out, str):
                    return out
                return None
            if st in ("failed", "canceled"):
                return None
            time.sleep(1.5)
        return None
    except Exception as e:
        logger.exception("Replicate error: %s", e)
        return None

# -------------------- Crypto Pay API helpers --------------------
def cryptopay_create_invoice(user_id: int, pack_key: str) -> Optional[Dict[str, Any]]:
    pack = PACKS[pack_key]
    headers = {
        "Crypto-Pay-API-Token": CRYPTO_PAY_API_TOKEN,
        "Content-Type": "application/json",
    }
    payload = {
        "asset": pack["asset"],
        "amount": str(pack["amount"]),
        "description": f"{pack['name']} for user {user_id}",
        "payload": f"{user_id}|{pack_key}",  # to identify whose invoice it is
        "expires_in": 3600,  # 1 hour
    }
    try:
        r = requests.post(f"{CRYPTO_PAY_BASE}/createInvoice", headers=headers, json=payload, timeout=30)
        r.raise_for_status()
        j = r.json()
        if not j.get("ok"):
            return None
        inv = j.get("result", {})
        pay_url = inv.get("pay_url") or inv.get("bot_invoice_url") or inv.get("web_app_invoice_url")
        return {
            "invoice_id": inv.get("invoice_id"),
            "pay_url": pay_url,
            "status": inv.get("status", "active"),
        }
    except Exception as e:
        logger.exception("CryptoPay createInvoice error: %s", e)
        return None


def cryptopay_get_invoice_status(invoice_id: int) -> Optional[str]:
    headers = {
        "Crypto-Pay-API-Token": CRYPTO_PAY_API_TOKEN,
        "Content-Type": "application/json",
    }
    try:
        r = requests.post(f"{CRYPTO_PAY_BASE}/getInvoices", headers=headers, json={"invoice_ids": str(invoice_id)}, timeout=30)
        r.raise_for_status()
        j = r.json()
        if not j.get("ok"):
            return None
        items = j.get("result", {}).get("items") or j.get("result", [])
        if isinstance(items, list) and items:
            return items[0].get("status")  # 'active' | 'paid' | 'expired'
        return None
    except Exception as e:
        logger.exception("CryptoPay getInvoices error: %s", e)
        return None

# -------------------- Telegram Handlers --------------------
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db = load_db()
    u = get_user(db, user.id)
    save_db(db)
    kb = [[InlineKeyboardButton("Buy credits", callback_data="buy")]]
    await update.message.reply_text(
        f"Hi, {user.first_name or 'friend'}! 👋\n\n"
        f"You currently have {u['credits']} credits.\n"
        f"Commands:\n"
        f"/buy — buy credits\n"
        f"/generate <prompt> — generate an image\n"
        f"/balance — show my balance",
        reply_markup=InlineKeyboardMarkup(kb)
    )

async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = load_db()
    u = get_user(db, update.effective_user.id)
    await update.message.reply_text(f"Your balance: {u['credits']} credits 💳")

async def cmd_buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_buy_menu(update)

async def show_buy_menu(update: Update):
    kb = [
        [InlineKeyboardButton(f"{PACKS[k]['name']} — {PACKS[k]['amount']} {PACKS[k]['asset']}", callback_data=f"buy_{k}")]
        for k in PACKS
    ]
    text = "Choose a credit pack:"
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb))
    else:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb))

async def cb_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "buy":
        await show_buy_menu(update)
        return

    if data.startswith("buy_"):
        pack_key = data.split("_", 1)[1]
        inv = cryptopay_create_invoice(query.from_user.id, pack_key)
        if not inv:
            await query.edit_message_text("Failed to create invoice. Please try again later.")
            return

        db = load_db()
        db.setdefault("invoices", {})[str(inv["invoice_id"])] = {
            "user_id": query.from_user.id,
            "pack": pack_key,
            "status": inv.get("status", "active"),
        }
        save_db(db)

        kb = [[InlineKeyboardButton("Pay", url=inv["pay_url"])],
              [InlineKeyboardButton("Check payment", callback_data=f"check_{inv['invoice_id']}")]]
        await query.edit_message_text(
            f"Invoice created ✅\n\n"
            f"Pack: {PACKS[pack_key]['name']}\n"
            f"Price: {PACKS[pack_key]['amount']} {PACKS[pack_key]['asset']}\n\n"
            f"Tap “Pay”, then come back and press “Check payment”.",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        return

    if data.startswith("check_"):
        invoice_id = int(data.split("_", 1)[1])
        st = cryptopay_get_invoice_status(invoice_id)
        if st == "paid":
            db = load_db()
            inv = db.get("invoices", {}).get(str(invoice_id))
            if not inv:
                await query.edit_message_text("Payment found, but not recognized in DB. Send /start.")
                return
            user_id = inv["user_id"]
            pack_key = inv["pack"]
            credits = PACKS[pack_key]["credits"]
            u = get_user(db, user_id)
            u["credits"] = u.get("credits", 0) + credits
            inv["status"] = "paid"
            save_db(db)
            await query.edit_message_text(f"Payment received ✅ Added {credits} credits. New balance: {u['credits']}")
        elif st == "active":
            await query.answer("Invoice not paid yet", show_alert=True)
        elif st == "expired":
            await query.edit_message_text("Invoice expired. Create a new one via /buy.")
        else:
            await query.answer("Could not fetch status. Try again later.")
        return

async def cmd_generate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        prompt = " ".join(context.args)
    else:
        await update.message.reply_text("Usage: /generate your prompt here")
        return

    db = load_db()
    u = get_user(db, update.effective_user.id)
    if u.get("credits", 0) <= 0:
        kb = [[InlineKeyboardButton("Buy credits", callback_data="buy")]]
        await update.message.reply_text("Not enough credits. Top up via /buy.", reply_markup=InlineKeyboardMarkup(kb))
        return

    sp = safe_prompt(prompt)
    msg = await update.message.reply_text("Generating… ⏳")
    url = generate_image_with_replicate(sp)

    if url:
        u["credits"] -= 1
        save_db(db)
        await msg.edit_text("Done! Sending image…")
        try:
            await update.message.reply_photo(url, caption=f"Prompt: {prompt}\nCredits left: {u['credits']}")
        except Exception:
            await update.message.reply_document(url, caption=f"Prompt: {prompt}\nCredits left: {u['credits']}")
    else:
        await msg.edit_text("Failed to generate. Please try another prompt.")

# -------------------- main --------------------
def main():
    if not TELEGRAM_BOT_TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN not set")
    if not REPLICATE_API_TOKEN:
        print("[WARN] REPLICATE_API_TOKEN not set — generation will fail")
    if not CRYPTO_PAY_API_TOKEN:
        print("[WARN] CRYPTO_PAY_API_TOKEN not set — payments will fail")

    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("buy", cmd_buy))
    app.add_handler(CommandHandler("generate", cmd_generate))
    app.add_handler(CallbackQueryHandler(cb_handler))

    print("Bot is running. Press Ctrl+C to stop.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
