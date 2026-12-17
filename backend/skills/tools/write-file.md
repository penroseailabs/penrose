---
name: write-file
description: How to make a page (.html, or the page a .pdf is printed from) that reads like a finished product: who reads it and where, its order, its look on a phone, pictures, links, and changing it later.
tools: write_file
---

Who reads it: someone who was not in this chat, often on a phone, often after it was forwarded to a group
chat and opened from there, sometimes in dark mode, sometimes printed. They need the page to stand on its own
and to answer their question in the first screen.

Its order:
- A header with the title and the few facts that frame everything (dates, place, who it is for), then an
  at-a-glance block: the plan, the answer or the totals in a few lines. Details come after, in the order
  the reader will use them (by day, by stop, by step).
- A page longer than about three phone screens gets a row of jump links under the header (`<a href="#day-3">`
  to each section's `id`), and parts a reader may skip (alternatives, fine print, long reviews) go in
  `<details><summary>...</summary>...</details>`, closed.
- End with the sources, linked, and the date it was prepared.

What goes in, from what the task found:
- Every place, booking, product and claim gets its link: a map link for a place, the official page for
  tickets and hours, the listing for a product or a stay, the review page a rating comes from. A fact
  with no link is one the reader cannot check or act on.
- Times, prices with their currency, opening hours, how long a thing takes, how to get there. Mark what is
  booked and what is still to book, and anything uncertain ("check at the counter").
- Pictures: when the task clipped pictures (`pictures`), show the ones that help, near what they show,
  `<img src="image:17" alt="Half Dome from Glacier Point">` with a one-line caption. When the user asked for
  pictures and there are none yet, clip them first (a step that finds and clips each one), then write.

How it looks:
- Phone first: one column, body text 16 px, line-height about 1.5, side padding 16 px, content no wider than
  about 720 px on a computer, images `max-width: 100%; height: auto`.
- A table of more than three columns does not fit a phone. Write each row as a card instead (a heading and
  a few label: value lines), or keep the table and let it scroll inside its own box:
  `.wide { overflow-x: auto } .wide table { min-width: 560px }`.
- One accent colour for headings, links and small marks; neutral backgrounds; status as small chips
  (`<span class="chip booked">Booked</span>`) rather than words lost in a sentence. Emoji only where they
  carry meaning, never one per line.
- Light and dark: `<meta name="color-scheme" content="light dark">`, colours in CSS variables, and a
  `@media (prefers-color-scheme: dark)` block that swaps them. Add `@media print` rules that drop shadows and
  backgrounds and keep a card from breaking across pages (`break-inside: avoid`).
- A simple chart, a timeline or a route can be inline SVG (bars, dots on a line, labelled stops): it needs no
  script. Checklists can be `<input type="checkbox">` rows a reader can tick (they are not saved).
- The system font stack (`system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`); it is what the phone
  already has.

Before you send it, read it as its reader would: does the first screen answer the question, does every
place have its link and its time, does each table fit a phone, is anything left from your own notes (refs,
"as discussed", the user's chat words)? An .html page is then drawn on the phone, at a phone's size, before it
is kept: when the journal says it "did not keep" it, what a reader would trip on follows (a part sticking out,
a squeezed table, a picture that did not show, type too small). Write it again, whole, with those fixed.

Changing it later: write the whole file again under the same name, with the user's change and everything
else kept, its pictures included (the same `image:N` refs still work). A new name is for a different page.
