# penrose's own apps

Small Android apps for work that is slow, or needs an account, in the apps people use. The data lives in the app, on
the user's phone; penrose operates it. They are made for agents: an app is a set of methods, each a line of text and the JSON
to send. How to design one: `PLAYBOOK.md`.

| app | what | package |
|---|---|---|
| `expenses/` | what the user spent: by month, category, ledger (a trip, a project) and person | `app.penrose.expenses` |
| `web/` | web pages read and used in hidden tabs of the phone's Chrome, several at once | `app.penrose.web` |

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

An agent that only has the phone does the same on the app's screen, which the kit makes from the same `app.json`
(`MethodScreen`): what the app is, the latest answer, and a field for each method.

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
Totals now (number of spends in brackets):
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
  change that ships: it is what makes a phone take the new version. The activity is the kit's `MethodScreen`. Ask for no Android permission the app can do without.
- `assets/app.json`: `id` (the folder's name), `name`, `package`, `description`, `opens_with` (the method shown when the
  app is opened) and `actions` (`name`, `description`, `args`, `example`). This is all an agent knows of the app.
- `src/`: a class named `<Name>Actions` that extends the kit's `AppTools` and does the actions, with a
  `case "<name>": return ...` for each, and the store it keeps its data in.
- `res/`: its name and icon. There is no screen to write.

What to put in them, and how to try it before it ships, is in `PLAYBOOK.md`.

## Build and publish

```
python android/build.py apps              # all of them, and the catalogue
python android/apps/build.py expenses     # one
python android/apps/build.py --out DIR    # somewhere else, to try them first
```

They land in `desktop/assets/android/apps` with `catalog.json`, which are committed and ship with penrose. The gateway
also fetches the catalogue once a day from the same folder of the public repository (`APPS_FEED`), so a new app, or a
newer version of one, reaches every phone once it is on `main` there, with no release: the agent knows of it at once and
the APK is downloaded, checked against the catalogue's SHA-256 and installed when it is first used. A penrose that is
offline goes on with the copy that shipped.
