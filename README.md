# Gift Studio 🎁

Zero-cost Telegram Bot + Mini App for custom virtual gifts
(Graduation, Romance, Friendship), in Amharic + English.

## How it works

1. User opens the Mini App from the bot's reply-keyboard button,
   or uses `/new` for a step-by-step intake in chat.
2. The draft (type, recipient, message, up to 12 photo links,
   optional Dropbox MP3) is saved to `drafts.json`.
3. The first draft per user is a free trial and goes straight to
   the admin for Approve / Reject.
4. Later drafts require payment proof (receipt photo or text)
   before they reach the admin.
5. Work starts only after the admin approves.

## Setup (Termux)

```bash
git clone https://github.com/ayuleo-ux/gift-studio.git
cd gift-studio
cat > .env <<'EOF'
BOT_TOKEN=your_bot_token_here
ADMIN_ID=9005907891
WEBAPP_URL=https://soft-genie-12baa4.netlify.app/
EOF
python bot.py
```

`.env`, `drafts.json`, `users.json`, and `state.json` are gitignored.
Never commit your BOT_TOKEN.

## Mini App

Deploy `webapp/index.html` to any HTTPS static host (e.g. Netlify)
and set `WEBAPP_URL` to that address. `Telegram.WebApp.sendData()`
only works when the Mini App is opened from the reply-keyboard
`web_app` button, which is how `bot.py` opens it.
