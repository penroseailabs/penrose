# How to build an app for penrose's agents

For whoever adds one, person or agent. `README.md` says how these apps are called, built and shipped; this says how to
design one. `expenses/` is the worked example.

## The idea

An app here is a **set of methods with a memory**. A method is a line of text that says what it does, and the JSON to
send. The app does the whole job and answers in text. It works like a tool, but nothing about it is defined in the
agent: all it needs to know is written in the app.

It is not a small version of a phone app. No forms, buttons, tabs, lists to scroll or pages to open. Expenses had them
at first: asked to read out ten of 75 records there, an agent spent 216 turns and 19 minutes tapping them open one by
one. On the screen it has now, the same request took six turns there and 31 seconds in all (2026-12-23).

The user sees results in the chat. They seldom open the app; when they do, they see what the agent sees.

## What you write, and what the kit gives

| You write | The kit (`kit/`) makes of it |
|---|---|
| `assets/app.json`: the app and its methods, in words | what the orchestrator reads of the app (`use_app`), the app's one screen (`MethodScreen`), and the help at the end of every refusal |
| `src/.../<Name>Actions.java`: a class that extends `AppTools` and does each method | both ways of calling it, the reading of the JSON, the permission check |
| `src/.../<Name>Store.java`: the data, in SQLite | |
| `AndroidManifest.xml`, `res/values/strings.xml` (its name), an icon | |

Start from a copy of `expenses/`: its manifest and icon are the pattern. The code is Java 8 (no `var`). In a method:

| From the kit | Does |
|---|---|
| `only(args, "ids", "text")` | refuses an argument the method does not have |
| `records(args, "spends")`, `ids(args)`, `id(value)` | the list a method works on, checked: at least one, of the right kind |
| `throw new Refused("...")` | nothing was done, and why |
| `new Table("id", "day", ...)`, `.row(...)` | the records of an answer. A cell is one line: line breaks become spaces and a vertical bar a slash. For long text, let `list` take `ids` and give those records in full, without a table |

Not in the kit yet, so copy it from `expenses/`: all or none in a transaction, removing and putting back, pages, what a
field was before, and the check for a second copy.

So there is no screen code and no change to penrose. Both ways in give the same answer:

- `use_app("Expenses.add", {...})`: the orchestrator, nothing on screen, milliseconds. The usual way.
- The screen: an agent that only has the phone opens the app and finds everything on one screen: what the app is, the
  latest answer, then each method with a field whose hint is the JSON to copy.

## 1. Decide whether it should exist

Yes, when all three hold:
- it keeps something that grows, or does something the agent cannot do itself (keep time, draw, change a file);
- the apps people use make the agent pay for it: an account, many screens, no way to read it back in one look;
- nobody else has to see or write in it. A shared bill belongs in Splitwise, a shared list in a Google Sheet.

No, when it repeats what penrose has: memories, look-ups, watches, writing a document.

## 2. Choose the methods

- **Three to six.** Usually `add`, `list`, `change`, `remove`, and one for what the app is really for.
- **One call does a whole piece of work.** `add` takes a list. All of it is done or none of it.
- **One name a thing.** The same field has the same name in every method and in every answer.
- **Flat JSON.** One list of flat objects at most, never a list inside a list.
- **Few required fields.** Anything with a sensible default is optional, and the answer shows what was assumed.
- **Nothing is lost.** `remove` keeps the record and its answer says how to put it back.
- **A second copy is noticed**, by where the record came from. Agents retry.

## 3. Write each method: three parts

```json
{
  "name": "add",
  "description": "Record spends, all of them or none. Answers with their ids and the new totals, so no list is needed after it.",
  "args": "Each spend needs what, amount and currency. It may have day (today when left out), ledger (its trip or project).",
  "example": {"spends": [{"what": "Moving van", "amount": 89, "currency": "USD", "ledger": "Austin move"}]}
}
```

- `description`: what it does, then what the answer already holds. That second half saves the call after it.
- `args`: what is needed, then what may be added, with its form (`YYYY-MM-DD`) where it is not plain from the example.
- `example`: a real call. This is what gets copied, so it must work as it stands. Show two records when they may differ.

Do not explain the answer here: make the answer explain itself. Do not list rules a refusal can teach. Every word is read
on every decision the orchestrator makes, whichever app it needs, so an app has 3,500 characters in all and an example 300 (tested).

`description` of the app: what it keeps, when to use it, and what it does not do. `opens_with`: the method, run
with `{}`, whose answer is on the screen when the app opens; it must be quick, and is normally the overview.

## 4. Write the answers

- **First line: what happened**, with the count. "Added just now, by this call: 3 spends".
- **Then the records**, with `Table`: a line each, with `#id` first. It leaves out empty columns and says once what is the same in every row.
- **Then what would be asked next**: the new totals, the next page's call, how to undo.
- **Nothing found** says what there is: the names in use, the first and last day.
- **Time is the phone's.** Say the date and the hour as the app understood them, with the weekday, and take a time that has passed as a mistake to ask about.
- **Units and currency beside every number.** Never add up what cannot be added.
- **Everything in it.** Never "3 more", without the call that shows them. Never a value shortened.

A refusal (`throw new Refused("...")`) says which record, what is wrong, what is right, and that nothing was done:
`spends[1]: "Lunch" needs currency: a three-letter code, such as USD. Nothing was recorded`. The kit adds the method's
example and `args`.

Be generous with what can only mean one thing (`3`, `"3"` and `"#3"` are one id; a ledger's capitals do not matter;
the kit takes one record without its list). Refuse what could mean two things, above all money, dates and people.

## 5. Things that go wrong

- An argument passed over in silence reads as done. Call `only(args, ...)` first in every method.
- `run` is called on several threads at once. Write in a transaction.
- Android carries 1 MB between two apps, so an answer has at most 300,000 characters. Give a long list pages.
- No internet permission, unless the app is for that. No sign-in, no first-run steps: the first call must work.
- An update must keep the data. Raise `versionCode`, and write `onUpgrade` when a table changes.

## 6. When the app has to act later

A reminder that is due is an ordinary Android notification, with all the agent needs in its text. Never a service that waits.

- Permissions: `POST_NOTIFICATIONS`, `USE_EXACT_ALARM` and `RECEIVE_BOOT_COMPLETED`. penrose installs with all of them granted, so nothing asks.
- One exact alarm, for the next thing due. Android forgets it on a restart, an update and a forced stop, and it is wrong
  after a change of the clock or time zone: set it again on `BOOT_COMPLETED`, `MY_PACKAGE_REPLACED`, `TIME_SET`,
  `TIMEZONE_CHANGED`, and on every call. Post what fell due meanwhile, and say that it is late.
- The phone may be off at that minute: it runs on the user's computer. The answer must not promise otherwise.
- penrose keeps every notification, but **a chat hears one only through a watch** that names the app and the words
  (`backend/app/watches.py`), and a watch wakes a task once. The answer that sets a reminder says which words its
  notification will have, so the orchestrator can set the watch. In the first trial it said only when the note was due: the
  notification came on the minute, no watch had been set, and the chat never heard of it.

## 7. Try it before it ships

Build it where the running penrose does not see it: `python android/apps/build.py --out <folder> <name>`.
Building into the usual folder puts it on the user's phone at its next use.

A folder here also joins the next full build and the backend's tests (`backend/tests/test_own_apps.py`), so keep one that is not ready out of `main`.

Then, on a phone that is not the user's (`scripts/test_phone.py`):

1. **The examples.** `python android/apps/try.py <serial> <folder> <name>` installs it and runs each `example` as written, in order, so
   what `add` makes is what the ids after it name. Dates in an example lie years ahead, or it is refused one day.
2. **The refusals.** The same with a method and its JSON: a missing field, a wrong name, broken JSON, an id that is not there. Is the
   answer enough to get it right next time? Then `--screen`: everything on one screen, no line cut.
3. **The smallest model**, thinking off, calling with `use_app`: ten or more ordinary requests, twenty times each. Half of them follow up on
   an earlier one ("remove that", "it was 154"). Check what lands in the app, not whether the reply reads well. A second penrose takes the
   app before it ships: put `catalog.json` and the APK, named `<name>-<version>.apk`, into `data/apps` of its data folder.
4. **The same model on the screen**: read everything, add, correct. It should take one call a turn and never scroll.
5. **The update** over the version before, with data in it.

When a model gets it wrong, change the words or the shape, not the model. What earlier trials showed:

- An example does more than any description. Agents copy it.
- One name for app and method (`Expenses.add`) was right in 199 of 200 calls. In a field of its own the app was left out in 41 of 100.
- A list of calls around the arguments gave broken JSON in 7 of 30. One call with its arguments: none in 550.
- A third less text in `app.json` cost nothing: 269 of 275 right before and after. The rest of the text was not being used.
- An agent often lists before it changes or removes, though it was told the ids. Let that be cheap: a short, quick `list`.
