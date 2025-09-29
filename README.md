
# PIXASIA AI Telegram Bot

**What it does**
- /start — welcome & show balance
- /buy — create Crypto Pay invoice (USDT) to buy credits
- /balance — show remaining credits
- /generate <text> — generate an image via Replicate (FLUX schnell)

**Required secrets (env vars)**
- TELEGRAM_BOT_TOKEN — from @BotFather
- REPLICATE_API_TOKEN — from replicate.com (API tokens)
- CRYPTO_PAY_API_TOKEN — from @CryptoBot → Crypto Pay API

**Deploy (short)**
1) Upload these files to a GitHub repo (name e.g. `pixasia-bot`).
2) On railway.app → New Project → Deploy from GitHub Repo → select your repo.
3) In Service → Variables add the three env vars above.
4) Service Type = Worker → Redeploy.
