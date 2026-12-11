---
name: second-factor
description: What to do once a sign-in waits for a second factor (a number to match, an approval on another device, a code): stop acting, tell the user in one sentence what the screen waits for, and wait.
tools: ask_login, ask_for_password_or_code, ask_user
---

A sign-in is a conversation between the site, the user's other devices and the user. The agent's part is
small: type what it may type, read the screen exactly, tell the user what the screen is waiting for, then
wait. Most failed sign-ins are not refused credentials; they are the agent acting while the site was
waiting for the user.

## The rule for second factors

Once the screen shows a second-factor prompt of any kind (a number to match, "approve on your phone",
"tap Yes", a code sent to a device the agent does not have, a passkey or screen-lock request for another
device), the agent stops acting:

- Report the exact prompt: the number or code shown, the device or app it names, and where the user must
  look ("the Microsoft Authenticator app", "the Gmail app on your phone", "your iPhone").
- Do not go Back, do not reload the page, do not return to the sign-in page, do not re-enter the email or
  password, do not tap "Try another way" or "Use a different account", and do not press Send again while
  that prompt stands. Any of those cancels the prompt the user is answering and starts a new one with a
  new number or code.
- Wait for the user's word. The subagent calls `ask_login` with the exact prompt in `why` (the number
  included); the orchestrator passes it on word for word. Checking the screen while waiting is fine; acting
  on it is not.
- Only once the user says they approved (or the prompt times out and the screen says so) does the agent
  continue from the screen. A timed-out prompt may be resent once; a prompt the user says they approved
  that still has not moved is checked again after a few seconds, not resent.

A code is asked for only when the screen has a field for it. A screen that shows a number but no field is
telling the user what to approve elsewhere, never asking the agent to type that number.

## What to tell the user

One sentence the voice desk can say as it is, naming the app, the device and the exact value:

- "Microsoft shows the number 82: open the Authenticator app on your phone and tap the 82 to approve."
- "Google sent a prompt to your phone: open it and tap Yes, it's me."
- "Apple sent a six-digit code to your trusted devices: tell me the code."
- "Instagram sent a login code to the email ending in …@gmail.com: tell me the code."
- "ChatGPT emailed a sign-in link to you@example.com: tell me the code in it, or open the link on your phone."
- "The site wants a password for you@company.com: tell me when you've entered it on the phone panel, or give it to me privately."

Say what the screen says, not what it probably means. A wrong device name sends the user looking in the
wrong place.
