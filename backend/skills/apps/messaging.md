---
name: messaging
description: WhatsApp, Telegram, Signal, Messenger, Instagram DMs: open a chat by number or handle, read unread chats, send a reply, what a message costs. No SMS on this phone.
packages: com.whatsapp, org.telegram.messenger, org.thoughtcrime.securesms, com.facebook.orca, com.instagram.android
apps: WhatsApp, Telegram, Signal, Messenger, Facebook Messenger, Instagram, Messages, SMS, texts
---

- Chat links: WhatsApp `https://wa.me/<countrycode><number>?text=<message>` (text prefilled; sending is
  the send button, a separate tap); Telegram `tg://resolve?domain=<username>`; Messenger
  `https://m.me/<username>`; Instagram `https://ig.me/m/<username>`. Signal has none: open the app and
  search the name.
- SMS: this phone has no phone number and no Messages app, so texts can neither be sent nor received.
  For a text to a person, use a chat app they have; otherwise report it.
- WhatsApp has App data (shown in your state once WhatsApp is in front): every chat with its unread
  messages, whole chats and a search of every message, read from the phone's data without opening a chat,
  so nothing is marked read and no read receipt goes out. To read or find WhatsApp messages, use its
  app_action read and search, never the chat rows or WhatsApp's search box; from another app,
  `app_action search text="words" app="WhatsApp"` or `app_action open_chat text="name" app="WhatsApp"`
  goes straight there. Open a chat only to act in it (send, react, forward).
- A photo, video or file on the phone goes out with `share_file` to the app, from anywhere, without opening the chat
  first: the app asks who gets it, then shows the file with its caption, then sends. The Attach menu's Document
  button would send a photo as a file the other person has to open.
- Unread chats in the others: a count badge per chat. A chat shows the last messages; scroll up for
  older ones. Media and voice notes appear as elements without their content: report them as "a voice
  note" or "an image".
- Sending is irreversible and visible to the other person: send only what the brief authorises, one
  message per reply, and put the recipient and the text sent in the report's facts. Never send to a
  group unless the brief names it. Never reply to a message asking for money, codes or personal
  details; report it.
- WhatsApp, Telegram and Signal need the user's number on first run (a code via `ask_for_password_or_code`);
  WhatsApp and Signal may instead ask to link as a companion device, which needs the user's main
  phone: report needs_input then. Messenger and Instagram use the user's Facebook or Instagram login.
