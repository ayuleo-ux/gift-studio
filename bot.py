#!/usr/bin/env python3
"""
Gift Studio - Telegram Bot (raw urllib, no external dependencies)

Flow:
  /start -> Mini App button (reply keyboard, so sendData works) or /new intake
  User submits draft -> saved to drafts.json
  First draft per user = free trial -> goes straight to ADMIN for Approve/Reject
  Later drafts -> user must send payment proof (receipt photo or text) first,
                  then it goes to ADMIN for Approve/Reject
  Work starts only after ADMIN approves.

Config (.env next to this file, never commit it):
  BOT_TOKEN=...
  ADMIN_ID=9005907891
  WEBAPP_URL=https://soft-genie-12baa4.netlify.app/

Run in Termux:  python bot.py
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent
DRAFTS_FILE = BASE / "drafts.json"
USERS_FILE = BASE / "users.json"
STATE_FILE = BASE / "state.json"
MAX_PHOTOS = 12
GIFT_TYPES = ("Graduation", "Romance", "Friendship")


# ---------------------------------------------------------------- config
def load_env():
    env_file = BASE / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "9005907891"))
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://soft-genie-12baa4.netlify.app/").strip()
API = f"https://api.telegram.org/bot{BOT_TOKEN}"


# ---------------------------------------------------------------- storage
def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)  # atomic: a crash mid-write cannot corrupt the file


drafts = load_json(DRAFTS_FILE, {})   # draft_id -> draft dict
users = load_json(USERS_FILE, {})     # user_id(str) -> {"free_trial_used": bool}
state = load_json(STATE_FILE, {"offset": 0})
sessions = {}                         # user_id(int) -> intake session (memory only)


# ---------------------------------------------------------------- telegram api
def api(method, params=None, timeout=35):
    """Call the Bot API. Returns the result, or None on any error (never raises).

    Fixes the old crashes:
    - HTTP 400: the error body is read and logged (Telegram explains why),
      instead of raising and killing the polling loop.
    - Read timeouts / network errors: caught, caller decides to retry.
    """
    data = urllib.parse.urlencode(params or {}).encode()
    req = urllib.request.Request(f"{API}/{method}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        print(f"[api] {method} HTTP {e.code}: {body[:300]}")
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"[api] {method} network error: {e}")
        return None
    if not payload.get("ok"):
        print(f"[api] {method} not ok: {payload.get('description')}")
        return None
    return payload.get("result")


def send(chat_id, text, reply_markup=None):
    params = {"chat_id": chat_id, "text": text[:4000]}  # no parse_mode = no entity 400s
    if reply_markup is not None:
        params["reply_markup"] = json.dumps(reply_markup)  # must be a JSON string
    return api("sendMessage", params)


def answer_callback(callback_id, text=""):
    api("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})


# ---------------------------------------------------------------- helpers
def dropbox_direct(url):
    """www.dropbox.com/...?dl=0 -> dl.dropboxusercontent.com/...?raw=1 (keeps rlkey)."""
    url = (url or "").strip()
    if "dropbox.com" not in url:
        return url
    parts = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(parts.query))
    query.pop("dl", None)
    query["raw"] = "1"  # rlkey/st stay untouched: new Dropbox links need them
    return urllib.parse.urlunsplit(
        ("https", "dl.dropboxusercontent.com", parts.path,
         urllib.parse.urlencode(query), "")
    )


def clean_links(raw, limit=MAX_PHOTOS):
    if isinstance(raw, list):
        items = raw
    else:
        items = re.split(r"[\s,]+", str(raw or ""))
    links = []
    for item in items:
        item = str(item).strip()
        if item.startswith(("http://", "https://")) and item not in links:
            links.append(dropbox_direct(item))
        if len(links) >= limit:
            break
    return links


def summary(d):
    photos = d.get("photos") or []
    lines = [
        f"🎁 Gift Studio draft {d['id']}",
        f"Type: {d.get('type') or '-'} (template: {d.get('template') or '-'})",
        f"For: {d.get('name') or '-'}",
        f"Message: {d.get('message') or '-'}",
        f"Photo links ({len(photos)}): " + ("\n".join(photos) if photos else "-"),
        f"Uploaded photos: {len(d.get('photo_file_ids') or [])} "
        f"(file_ids in drafts.json)",
        f"Music: {d.get('music') or '-'}",
        f"From user: {d['user_id']} (@{d.get('username') or '-'})",
        "Trial: FREE (first draft)" if d.get("is_free") else "Trial: PAID draft",
    ]
    if d.get("payment_proof"):
        lines.append(f"Payment proof: {d['payment_proof']}")
    return "\n".join(lines)


def admin_keyboard(draft_id):
    return {"inline_keyboard": [[
        {"text": "✅ Approve", "callback_data": f"ok:{draft_id}"},
        {"text": "❌ Reject", "callback_data": f"no:{draft_id}"},
    ]]}


def notify_admin(d):
    text = summary(d)
    if d.get("payment_photo"):  # receipt photo: show it with the buttons
        result = api("sendPhoto", {
            "chat_id": ADMIN_ID,
            "photo": d["payment_photo"],
            "caption": text[:1000],
            "reply_markup": json.dumps(admin_keyboard(d["id"])),
        })
        if result:
            _send_draft_photos(d)
            return True
    result = send(ADMIN_ID, text, reply_markup=admin_keyboard(d["id"]))
    if not result:
        print(f"[admin] FAILED to notify ADMIN_ID={ADMIN_ID} about draft {d['id']}. "
              "Check ADMIN_ID in .env and that the admin has pressed /start on the bot.")
        return False
    _send_draft_photos(d)
    return True


def _send_draft_photos(d):
    for file_id in d.get("photo_file_ids") or []:
        api("sendPhoto", {"chat_id": ADMIN_ID, "photo": file_id,
                          "caption": f"Draft {d['id']} photo"})


# ---------------------------------------------------------------- draft flow
def free_trial_available(user_id):
    if users.get(str(user_id), {}).get("free_trial_used"):
        return False
    # one pending free draft at a time, so the trial cannot be farmed
    return not any(
        d["user_id"] == user_id and d.get("is_free") and d["status"] in
        ("pending_admin", "awaiting_payment")
        for d in drafts.values()
    )


def create_draft(user, data):
    user_id = user["id"]
    draft = {
        "id": uuid.uuid4().hex[:8],
        "user_id": user_id,
        "username": user.get("username"),
        "type": str(data.get("type") or data.get("t") or "")[:40],
        "template": str(data.get("template") or data.get("tp") or "")[:40],
        "name": str(data.get("name") or data.get("n") or "")[:120],
        "message": str(data.get("message") or data.get("m") or "")[:1000],
        "photos": clean_links(data.get("photos") or data.get("p") or []),
        "photo_file_ids": list(data.get("photo_file_ids") or [])[:MAX_PHOTOS],
        "music": dropbox_direct(str(data.get("music") or data.get("mu") or ""))[:500] or None,
        "is_free": free_trial_available(user_id),
        "payment_proof": None,
        "payment_photo": None,
        "created_at": int(time.time()),
    }
    if draft["is_free"]:
        draft["status"] = "pending_admin"
        drafts[draft["id"]] = draft
        save_json(DRAFTS_FILE, drafts)
        notify_admin(draft)
        send(user_id, "✅ Draft ተልኳል! ይህ የእርስዎ ነፃ ሙከራ (free trial) ነው።\n"
                      "Admin ሲያጸድቅ እናሳውቅዎታለን። / Your free draft was sent for approval.")
    else:
        draft["status"] = "awaiting_payment"
        drafts[draft["id"]] = draft
        save_json(DRAFTS_FILE, drafts)
        sessions[user_id] = {"step": "payment", "draft_id": draft["id"]}
        send(user_id, "🎁 Draft ተቀምጧል። ነፃ ሙከራዎን ተጠቅመዋል።\n"
                      "እባክዎ የክፍያ ማረጋገጫ (receipt photo ወይም text) ይላኩ።\n"
                      "Please send your payment proof (receipt photo or text) to continue.")
    return draft


def attach_payment(user_id, proof_text=None, photo_id=None):
    session = sessions.get(user_id) or {}
    draft = drafts.get(session.get("draft_id", ""))
    if not draft or draft["status"] != "awaiting_payment":
        # fall back to the user's newest draft waiting for payment
        waiting = [d for d in drafts.values()
                   if d["user_id"] == user_id and d["status"] == "awaiting_payment"]
        draft = max(waiting, key=lambda d: d["created_at"], default=None)
    if not draft:
        return False
    draft["payment_proof"] = proof_text
    draft["payment_photo"] = photo_id
    draft["status"] = "pending_admin"
    save_json(DRAFTS_FILE, drafts)
    sessions.pop(user_id, None)
    notify_admin(draft)
    send(user_id, "✅ የክፍያ ማረጋገጫ ደርሷል። Admin ሲያጸድቅ እናሳውቅዎታለን።\n"
                  "Payment proof received, waiting for admin approval.")
    return True


# ---------------------------------------------------------------- user flow
def send_start(chat_id):
    text = ("ሰላም! 🎁 Gift Studio\n"
            "ለ Graduation፣ Romance ወይም Friendship ልዩ virtual gift ይፍጠሩ።\n"
            "Mini App ክፈቱ ወይም /new ብለው ይጀምሩ።")
    # sendData only works from a REPLY-keyboard web_app button (not inline/menu),
    # and the URL must be HTTPS - otherwise Telegram returns HTTP 400.
    if WEBAPP_URL.startswith("https://"):
        keyboard = {
            "keyboard": [[{"text": "🎁 Gift ፍጠር / Create gift",
                           "web_app": {"url": WEBAPP_URL}}]],
            "resize_keyboard": True,
        }
        if send(chat_id, text, reply_markup=keyboard):
            return
        print("[start] web_app keyboard failed, falling back to plain text")
    send(chat_id, text + "\n/new ብለው ይጀምሩ።")


def start_intake(user_id):
    sessions[user_id] = {"step": "type", "data": {}}
    keyboard = {"inline_keyboard": [[
        {"text": t, "callback_data": f"type:{t}"} for t in GIFT_TYPES
    ]]}
    send(user_id, "ምን ዓይነት gift ነው? / Choose a type:", reply_markup=keyboard)


def handle_text(user, text):
    user_id = user["id"]
    session = sessions.get(user_id)

    if text.startswith("/start"):
        sessions.pop(user_id, None)
        send_start(user_id)
        return
    if text.startswith("/new"):
        start_intake(user_id)
        return
    if text.startswith("/samples"):
        send(user_id,
             "🎁 Gift Studio samples\n\n"
             "🎓 Graduation — የወርቅ 3D/360° ገጽ ከፎቶ ring እና ሙዚቃ ጋር\n"
             "💖 Romance — የፍቅር ገጽ በልብ animation\n"
             "🤝 Friendship — ለጓደኛ አስደሳች ገጽ በኮከብ animation\n\n"
             f"Sampleዎቹን Mini App ውስጥ ይመልከቱ: {WEBAPP_URL}\n"
             "መጀመሪያ 1 FREE trial draft አለዎት። /new ብለው ይጀምሩ።")
        return
    if text.startswith("/cancel"):
        sessions.pop(user_id, None)
        send(user_id, "ተሰርዟል። / Cancelled. /start")
        return
    if text.startswith("/myid"):
        send(user_id, f"Your Telegram ID: {user_id}\n"
                      f"Bot ADMIN_ID: {ADMIN_ID}\n"
                      + ("✅ Match: you are the admin." if user_id == ADMIN_ID
                         else "❌ No match: put your ID as ADMIN_ID in .env"))
        return
    if text.startswith("/pending") and user_id == ADMIN_ID:
        pending = [d for d in drafts.values() if d["status"] == "pending_admin"]
        send(user_id, f"Pending drafts: {len(pending)}")
        for d in pending:  # resend each with Approve/Reject buttons
            notify_admin(d)
        return

    if session and session.get("step") == "payment":
        attach_payment(user_id, proof_text=text[:1000])
        return
    if not session:
        send_start(user_id)
        return

    data = session.setdefault("data", {})
    step = session.get("step")
    if step == "name":
        data["name"] = text[:120]
        session["step"] = "message"
        send(user_id, "መልእክቱን ይጻፉ / Write your message:")
    elif step == "message":
        data["message"] = text[:1000]
        session["step"] = "photos"
        send(user_id, f"ፎቶዎችን በቀጥታ ይላኩ (እስከ {MAX_PHOTOS})፣ ወይም የፎቶ link ይላኩ።\n"
                      "ሲጨርሱ 'done' ይጻፉ፣ ፎቶ ከሌለ 'skip':")
    elif step == "photos":
        if text.lower() in ("skip", "done"):
            data.setdefault("photos", [])
            data.setdefault("photo_file_ids", [])
        else:
            data["photos"] = clean_links(text)
        session["step"] = "music"
        send(user_id, "የሙዚቃ (MP3) link ይላኩ ወይም 'skip':")
    elif step == "music":
        data["music"] = None if text.lower() == "skip" else dropbox_direct(text)
        sessions.pop(user_id, None)
        create_draft(user, data)
    else:
        send_start(user_id)


def handle_photo(user, file_id):
    """A normal photo: gift photo during intake, payment receipt otherwise."""
    user_id = user["id"]
    session = sessions.get(user_id)
    if session and session.get("step") == "photos":
        data = session.setdefault("data", {})
        ids = data.setdefault("photo_file_ids", [])
        if len(ids) >= MAX_PHOTOS:
            send(user_id, f"ከፍተኛው {MAX_PHOTOS} ፎቶ ነው። 'done' ይጻፉ።")
            return
        ids.append(file_id)
        send(user_id, f"📷 ፎቶ {len(ids)}/{MAX_PHOTOS} ደርሷል። "
                      "ሌላ ፎቶ ይላኩ ወይም 'done' ይጻፉ።")
        return
    attach_payment(user_id, photo_id=file_id)


def handle_webapp_data(user, raw):
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        send(user["id"], "⚠️ Data አልተነበበም። እንደገና ይሞክሩ ወይም /new ይጠቀሙ።")
        return
    if not isinstance(data, dict):
        send(user["id"], "⚠️ Data አልተነበበም። /new ይጠቀሙ።")
        return
    create_draft(user, data)


def handle_callback(query):
    user_id = query["from"]["id"]
    data = query.get("data") or ""

    if data.startswith("type:"):
        gift_type = data.split(":", 1)[1]
        if gift_type in GIFT_TYPES:
            sessions[user_id] = {"step": "name", "data": {"type": gift_type}}
            answer_callback(query["id"], gift_type)
            send(user_id, "Gift ለሚሰጠው ሰው ስም? / Recipient name:")
        else:
            answer_callback(query["id"])
        return

    if data.startswith(("ok:", "no:")):
        if user_id != ADMIN_ID:  # only the admin gate can decide
            answer_callback(query["id"], "Not allowed")
            return
        action, draft_id = data.split(":", 1)
        draft = drafts.get(draft_id)
        if not draft or draft["status"] != "pending_admin":
            answer_callback(query["id"], "Already handled")
            return
        approved = action == "ok"
        draft["status"] = "approved" if approved else "rejected"
        save_json(DRAFTS_FILE, drafts)
        if approved and draft.get("is_free"):
            users.setdefault(str(draft["user_id"]), {})["free_trial_used"] = True
            save_json(USERS_FILE, users)
        answer_callback(query["id"], "Approved ✅" if approved else "Rejected ❌")
        message = query.get("message") or {}
        if message.get("message_id"):
            api("editMessageReplyMarkup", {
                "chat_id": ADMIN_ID,
                "message_id": message["message_id"],
                "reply_markup": json.dumps({"inline_keyboard": []}),
            })
        send(draft["user_id"],
             "🎉 ጸድቋል! ሥራ ጀምረናል። / Approved, we started your gift!"
             if approved else
             "ይቅርታ፣ draft አልጸደቀም። / Sorry, your draft was not approved.")
        return

    answer_callback(query["id"])


def handle_update(update):
    if "callback_query" in update:
        handle_callback(update["callback_query"])
        return
    message = update.get("message") or {}
    user = message.get("from") or {}
    if not user.get("id"):
        return
    if "web_app_data" in message:
        handle_webapp_data(user, message["web_app_data"].get("data", ""))
    elif "photo" in message:
        # largest photo size is last
        handle_photo(user, message["photo"][-1]["file_id"])
    elif "text" in message:
        handle_text(user, message["text"].strip())


# ---------------------------------------------------------------- polling
def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN missing: put it in .env (never commit .env)")
    print(f"Gift Studio bot running. Admin={ADMIN_ID} WebApp={WEBAPP_URL}")
    backoff = 1
    while True:
        updates = api("getUpdates", {
            "offset": state["offset"],
            "timeout": 25,  # long-poll; socket timeout (35s) must stay above this
            "allowed_updates": json.dumps(["message", "callback_query"]),
        }, timeout=35)
        if updates is None:  # timeout / 400 / 409 / network: wait, never crash
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)
            continue
        backoff = 1
        for update in updates:
            state["offset"] = update["update_id"] + 1
            save_json(STATE_FILE, state)
            try:
                handle_update(update)
            except Exception as e:  # one bad update must not kill the bot
                print(f"[update] error: {e!r}")


if __name__ == "__main__":
    main()
