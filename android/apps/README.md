# penrose's own apps

Small Android apps for work that is slow, or needs an account, in the apps people use. The data lives in the app, on
the user's phone; penrose operates it. Each has an ordinary screen, so the user can open it, read it and correct it.

| app | what | package |
|---|---|---|
| `expenses/` | what the user spent: by month, category, ledger (a trip, a project) and person | `app.penrose.expenses` |

## How penrose uses one

```
orchestrator   use_app(action="Expenses.add", args={spends: [...]})
   |           what each app does and takes is in its context (`penrose_apps`), from the catalogue
gateway        POST /devices/{slot}/apps/run        backend/app/gateway/own_apps.py
   |           missing or old on the phone: installs the APK and goes on
home app       {"cmd":"app_run", ...} on `relayhome`     android/home/.../OwnApps.java
   |           Android's own way between apps: a call on a content provider
the app        ExpenseActions.run("add", args)    answers with text, which is what the agent reads
```

No lease, no phone agent and nothing on screen: a call takes a few milliseconds, about 200 when Android has to start
the app for it. It can run while a step works on the phone.

**What the agent reads.** Text, made to be read once: what was done in the first line, then a table, a line a record
under a line of column names, then what it would ask next. One call to record three spends:

```
Added just now, by this call: 3 spends, 165.20 USD (3)
id | day | what | amount | category | ledger | paid_by
#1 | 2026-03-14 | Moving van | 89.00 USD | Transport | Austin move | user
#2 | 2026-03-14 | Boxes and tape | 22.00 USD | Home | Austin move | user
#3 | 2026-03-15 | Trader Joe's | 54.20 USD | Groceries | - | Sam
Totals now:
month 2026-03: 165.20 USD (3)
ledger Austin move: 111.00 USD (2)
```

A column nobody filled is left out. Nothing found says which names are in use; what was refused says how to put it
right. In `app_results` each action has an item: `{"action": "Expenses.add", "answer": [the lines]}`, or `failed` with
the reason, or `not_run`.

**Who may call.** The provider asks for `app.penrose.permission.USE_APP_TOOLS`, a signature permission the home app
defines: Android gives it only to apps signed with penrose's key. The home app calls only apps with that signature, and
its socket lets in only adb and root.

**What comes back later** needs nothing here: an app that has something to say (a reminder that is due) posts an
Android notification, which penrose already hears (backend/app/notifications.py), and a watch can start a task on it.

## Adding one

A folder beside `expenses/`:

- `AndroidManifest.xml`: package `app.penrose.<name>`, the launcher activity, and the provider: class, authority
  `<package>.tools`, `exported`, and the permission above (also as `uses-permission`). Raise `versionCode` with every
  change that ships: it is what makes a phone take the new version. Ask for no Android permission the app can do without.
- `assets/app.json`: `id` (the folder's name), `name`, `package`, `description` and `actions` (`name`, `description`,
  `args`: what each takes, in words, and `example`: the arguments of one real call). This is all the agent knows of the
  app, so write it as you would a tool's description: when to use the app and when not, what is required, what the
  answer already holds. The agent sees an action as `<name>.<action>`, such as `Expenses.add`.
- `src/`: a class that extends the kit's `AppTools` (`kit/`) and does the actions. It answers with text: `Table` for the
  records, `Refused` for what the caller got wrong, in words that say how to put it right, and `only` so that an
  argument the action does not have is refused, not passed over.
- `res/`, and names. The phone agent reads the screen by class names and view ids, so they say what a thing is:
  `SpendListActivity`, `SpendFormActivity`, `@id/save_spend`, never `MainActivity` or `button1`. A row is one text with
  everything in it, and an empty field has a hint. The agent's answers come first; the screen may be plain.

What makes an app good for an agent: one call does a whole piece of work (many spends, all or none); the answer holds
what would be asked next (the new totals); doing the same thing twice is noticed; nothing is lost for good; and names
come back as they are in use. Try it with the smallest model penrose offers, thinking off: what that one gets wrong is
usually the interface.

## Build and publish

```
python android/build.py apps              # all of them, and the catalogue
python android/apps/build.py expenses     # one
```

They land in `desktop/assets/android/apps` with `catalog.json`, which are committed and ship with penrose. The gateway
also fetches the catalogue once a day from the same folder of the public repository (`APPS_FEED`), so a new app, or a
newer version of one, reaches every phone once it is on `main` there, with no release: the agent knows of it at once and
the APK is downloaded, checked against the catalogue's SHA-256 and installed when it is first used. A penrose that is
offline goes on with the copy that shipped.
