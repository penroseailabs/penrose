import React, { useEffect, useMemo, useState } from "react";
import ReactDOM from "react-dom/client";
import "@fontsource-variable/inter";
import Rich from "../components/Rich";
import { SurfaceActions } from "../components/Surface";
import { applyTheme } from "../lib/theme";
import "../styles/tokens.css";
import "../styles/base.css";
import "../styles/app.css";

/**
 * A page for looking at rich text (components/Rich.tsx) without the app around it: /rich-preview.html on the dev
 * server. Every reply here is invented. Pictures and link previews, which the app asks its own API for, are answered
 * on this page: a drawn placeholder for a picture, nothing for a link.
 *
 * `?narrow` draws the replies at a phone's width, `?dark` or `?light` in that theme, `?only=fold` one reply alone, and
 * `?stream` writes the replies out as a run would.
 */

const params = new URLSearchParams(location.search);

const realFetch = window.fetch.bind(window);
window.fetch = async (input, init) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  const path = url.replace(location.origin, "");
  if (path.startsWith("/api/runs/"))
    return new Response(await placeholder(path), { headers: { "content-type": "image/png" } });
  if (path.startsWith("/api/link-preview")) return Response.json(fakePreview(path));
  if (path.startsWith("/api/")) return new Response("{}", { status: 404 });
  return realFetch(input, init);
};

/** What the computer would say about a link (backend/app/linkpreview.py), made up. */
function fakePreview(path: string) {
  const href = new URLSearchParams(path.split("?")[1] || "").get("url") || "";
  const host = new URL(href).hostname.replace(/^www\./, "");
  const hue = [...host].reduce((sum, c) => sum + c.charCodeAt(0), 0) % 360;
  const image = `data:image/svg+xml;utf8,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="320" height="480"><rect width="320" height="480" fill="hsl(${hue} 30% 55%)"/><text x="160" y="250" font-family="sans-serif" font-size="34" fill="white" text-anchor="middle">${host}</text></svg>`)}`;
  return { url: href, host, site: null, title: `A page on ${host}`, description: "What the page says about itself.", image };
}

/** A flat picture with its number on it, in the shape its address asks for (`?w=…&h=…`). */
function placeholder(path: string): Promise<Blob> {
  const query = new URLSearchParams(path.split("?")[1] || "");
  const [w, h] = [Number(query.get("w")) || 480, Number(query.get("h")) || 360];
  const n = Number(/images\/(\d+)/.exec(path)?.[1]) || 0;
  const canvas = Object.assign(document.createElement("canvas"), { width: w, height: h });
  const ctx = canvas.getContext("2d")!;
  ctx.fillStyle = `hsl(${(n * 47) % 360} 28% 62%)`;
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = "rgba(255,255,255,0.85)";
  ctx.font = `600 ${Math.round(Math.min(w, h) / 4)}px sans-serif`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(String(n), w / 2, h / 2);
  return new Promise((resolve) => canvas.toBlob((blob) => resolve(blob!), "image/png"));
}

const shot = (n: number, caption: string, w = 486, h = 1080) =>
  `![${caption}](/api/runs/demo/images/${n}?w=${w}&h=${h}#${w}x${h})`;

const SAMPLES: { id: string; title: string; text: string }[] = [
  {
    id: "surface",
    title: "A surface (A2UI Express): options and buttons",
    text: `Three nonstop flights on Friday morning. I'd take JetBlue: it lands first and is the cheapest.

<a2ui>
root = Column([jetblue, delta, united])
jetblue = Card(Column([Row([Text("**JetBlue 616**"), Text("**$189**")], "spaceBetween"), Text("SFO 7:05 AM to JFK 3:40 PM, 5 h 35 m", "caption"), bookJetblue]))
bookJetblue = Button(Text("Book JetBlue"), "primary", Event("book", userMessage="Book the JetBlue 616 flight at $189"))
delta = Card(Column([Row([Text("**Delta 412**"), Text("**$214**")], "spaceBetween"), Text("SFO 8:30 AM to JFK 5:02 PM, 5 h 32 m", "caption"), bookDelta]))
bookDelta = Button(Text("Book Delta"), _, Event("book", userMessage="Book the Delta 412 flight at $214"))
united = Card(Column([Row([Text("**United 1580**"), Text("**$236**")], "spaceBetween"), Text("SFO 9:15 AM to EWR 5:50 PM, 5 h 35 m", "caption"), bookUnited]))
bookUnited = Button(Text("Book United"), _, Event("book", userMessage="Book the United 1580 flight at $236"))
</a2ui>

Prices are from the airline apps a minute ago and can change.`,
  },
  {
    id: "surface-amounts",
    title: "A surface: a long name beside an amount",
    text: `The two largest.

<a2ui>
root = Column([a, b])
a = Card(Column([Row([Text("**Moving truck, two days (incl. the $100.00 deposit)**"), Text("**$5,950.00**")], "spaceBetween"), Text("March 14 · Transport", "caption")]))
b = Card(Column([Row([Text("**Order AB12CD34EF56GH78IJ90KL12MN34OP56QR78ST90**"), Text("**$14,123.35**")], "spaceBetween"), Text("March 12 · Home", "caption")]))
</a2ui>`,
  },
  {
    id: "surface-links",
    title: "A surface: findings that open their pages, with pictures",
    text: `Both are streaming now. *The Quiet Harbor* is the one to start with.

<a2ui>
root = Column([first, second])
first = Card(Column([openFirst, Row([Button(Text("Rotten Tomatoes"), "borderless", openUrl("https://www.rottentomatoes.com/m/the_quiet_harbor"))])]))
openFirst = Button(Row([Image("https://www.netflix.com/title/81234567", "The Quiet Harbor", "cover", "smallFeature"), Column([Text("**The Quiet Harbor**"), Text("2023 · Netflix, included with every plan", "caption")], weight=1)]), "borderless", openUrl("https://www.netflix.com/title/81234567"))
second = Card(Column([openSecond, Row([Button(Text("Rotten Tomatoes"), "borderless", openUrl("https://www.rottentomatoes.com/m/north_of_nowhere"))])]))
openSecond = Button(Row([Image("/api/runs/demo/images/7?w=320&h=480#320x480", "North of Nowhere", "cover", "smallFeature"), Column([Text("**North of Nowhere**"), Text("2021 · Hulu, or $3.99 to rent on Apple TV", "caption")], weight=1)]), "borderless", openUrl("https://www.hulu.com/movie/north-of-nowhere-5f1c2e"))
</a2ui>`,
  },
  {
    id: "surface-form",
    title: "A surface: a small form",
    text: `I can book the table. Tell me when and for how many.

<a2ui>
root = Card(Column([Text("### Table at Luca's"), size, time, notes, go]))
size = ChoicePicker("Party size", "mutuallyExclusive", [{label: "2 people", value: "2"}, {label: "4 people", value: "4"}, {label: "6 people", value: "6"}], $/party, "chips")
time = ChoicePicker("Time", "mutuallyExclusive", [{label: "6:30 PM", value: "6:30 PM"}, {label: "7:15 PM", value: "7:15 PM"}, {label: "8:00 PM", value: "8:00 PM"}], $/time, "chips")
notes = TextField("Anything they should know?", $/notes)
go = Button(Text("Book it"), "primary", Event("reserve", {people: $/party, time: $/time, note: $/notes}, userMessage="Book the table at Luca's"))
$/party = ["2"]
$/time = ["7:15 PM"]
$/notes = ""
</a2ui>`,
  },
  {
    id: "surface-broken",
    title: "A surface the window cannot draw",
    text: `Here is your order.

<a2ui>
root = Carousel([a, b])
a = Text("One")
</a2ui>

The rest of the reply is still read.`,
  },
  {
    id: "numbers",
    title: "Phone numbers and references",
    text: `You're checked in, and I sent the boarding pass to the family group.

- **Flight:** Delta DL 1432, Columbus → Atlanta, Sat 5 Dec, 3:20 PM
- **PNR:** **KXRPQK**, booking reference GH7T2M
- **Order #4471220865** for the seat upgrade, $39.00 on your Visa ending 4411
- **Paid extras:** none

The repair is booked too: case **RNA250117004213**, serial 3ZTKQ0428815, model WX5200AB. The technician is Dale, at **+1 614 555 0142**. If he doesn't call by noon, ring the service desk on 1-800-555-0199 or (614) 555-0177.

Their confirmation text went to your mobile, 6145550123. Your account number 123456789012 and the total of 1284.50 are left as they are, and so is the date 2026-12-05.`,
  },
  {
    id: "gallery",
    title: "Three pictures or more",
    text: `Here are the apps on the phone, largest first. Nothing is removed yet.

${[1, 2, 3, 4, 5, 6].map((n) => shot(n, `Installed apps ${n}/6`)).join("\n")}

The two that take the most room:

${shot(7, "Photos, 873 MB", 640, 420)} ${shot(8, "Maps offline areas, 651 MB", 640, 420)}

Which should I uninstall?`,
  },
  {
    id: "table",
    title: "A table of long cells",
    text: `I found three well-rated cotton kitchen towel sets. Which one should I order?

| Option | Set | Price | Ratings |
|---|---|---|---|
| **Lane Linen** multi-weave cotton, 18×28 in | 6 towels | $12.99 (list $16.99) | 4.3★ · 13.7K |
| **Encasa** super-absorbent tea towels, beige | 4 towels | $14.50 (list $24.00) | 4.3★ · 513 |
| **Amazon Basics** fade-resistant hand towels, black | 6 towels | $15.98 (list $21.99) | 4.3★ · 8.7K |

Two columns stay a table:

| Category | Size |
|---|---|
| Apps | 7.8 GB |
| System | 31 GB |
| **Total used** | **39 GB** |`,
  },
  {
    id: "grid",
    title: "A grid of figures: many columns, most cells empty",
    text: `**Camping weekend: $1,240.00 in all**

\`\`\`mermaid
sankey-beta
Weekend total,Gear,520
Weekend total,Food,310
Weekend total,Fuel,160
Weekend total,Campsite,250
Gear,Visa,400
Gear,Cash,120
Food,Cash,90
Food,Amex,220
Fuel,Visa,160
Campsite,Debit,250
\`\`\`

| Category | Cash | Visa | Amex | Debit | Gift card | Sam | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| Gear | 120.00 | 400.00 | – | – | – | – | **520.00** |
| Food | 90.00 | – | 220.00 | – | – | – | **310.00** |
| Fuel | – | 160.00 | – | – | – | – | **160.00** |
| Campsite | – | – | – | 250.00 | – | – | **250.00** |
| **Total** | **210.00** | **560.00** | **220.00** | **250.00** | **0.00** | **0.00** | **1,240.00** |`,
  },
  {
    id: "sources",
    title: "Sources",
    text: `**For the quietest kitchen, get a dishwasher rated 42 dBA or lower.** Most "quiet" models only reach that on the eco cycle.

Sources:

- Reddit: r/Appliances and r/HomeImprovement
- [Dana Holt, "How Loud Is 42 dBA, Really?"](https://www.youtube.com/watch?v=aaaaaaaaaaa)
- [The Appliance Desk, "Top 20 Quiet Dishwashers"](https://www.example.com/quiet-dishwashers)
- YouTube: [Bench Tests](https://www.youtube.com/watch?v=dQw4w9WgXcQ)
- Wikipedia, Dishwasher: [noise ratings](https://en.wikipedia.org/wiki/Dishwasher)
- YouTube: [Bench Tests](https://www.youtube.com/watch?v=aaaaaaaaaab), [Sound Lab](https://www.youtube.com/watch?v=aaaaaaaaaac) (noise tests), [Top 10 quiet dishwashers](https://www.youtube.com/watch?v=aaaaaaaaaad). Two of the reviewers were sent free units.
- Reddit, quiet dishwashers: [first impressions](https://www.reddit.com/r/Appliances/comments/aaa/), [after a month](https://www.reddit.com/r/Appliances/comments/bbb/)
- Product pages of the two shops

I haven't checked prices or stock. Two shops carry it: [Hearth & Co at $849](https://www.example.com/listing/1) and [the maker's own page](https://www.wikipedia.org/), plus shipping. I can look them up if you'd like.`,
  },
  {
    id: "fold",
    title: "A long reply with sections (folded when come back to)",
    text: `**When:** you can apply now. The on-time deadline has passed, but the programme still takes late applications.

## How to apply

Fill in the written form and record a one-minute founder video. There is no fee. ${"Each founder answers a few questions about what they have built and how far along it is. ".repeat(3)}

1. Create the account and add every founder.
2. Answer the written questions.
3. Upload the video and submit.

## How they evaluate

They read for the team first, then for evidence that people want the product. ${"Partners skim hundreds of forms a day, so the first two sentences of each answer carry most of the weight. ".repeat(4)}

| What they look at | Weight |
|---|---|
| Founders | Highest |
| Traction | High |
| Idea | Lower |

## Similar companies

Three earlier batches funded phone-agent products. ${"None of them ships a consumer app that works across the apps a person already has signed in. ".repeat(4)}

- Northwind Mobile, developer tooling
- Fabrikam Assist, enterprise automation

## Other competitors

The large assistants are the real competition, not the startups. ${"They are bundled with the phone, but they still hand most tasks back to the person. ".repeat(4)}

- Contoso Assistant
- Tailspin Agent

**Not checked:** companies from older batches, and the current state of your own product. Those are what they will judge you on most.

Sources:

- [Programme FAQ](https://www.example.org/faq)
- [How to apply](https://www.example.org/apply)

I can draft the written answers next if that would help.`,
  },
];

function Sample({ title, text }: { title: string; text: string }) {
  const streamed = params.has("stream");
  const [length, setLength] = useState(streamed ? 0 : text.length);
  useEffect(() => {
    if (!streamed || length >= text.length) return;
    const timer = window.setTimeout(() => setLength((n) => Math.min(text.length, n + 14)), 30);
    return () => window.clearTimeout(timer);
  }, [streamed, length, text.length]);
  return (
    <section style={{ marginBottom: 36 }}>
      <p
        style={{
          margin: "0 0 10px",
          fontSize: 11,
          letterSpacing: "0.06em",
          textTransform: "uppercase",
          color: "var(--ink-3)",
        }}
      >
        {title}
      </p>
      <div className="relay">
        <Rich streaming={streamed && length < text.length}>{text.slice(0, length)}</Rich>
      </div>
    </section>
  );
}

function Preview() {
  const only = params.get("only");
  // What a tap on a surface would send as the user's message, shown instead of sent.
  const [sent, setSent] = useState("");
  const actions = useMemo(() => ({ send: setSent, disabled: false }), []);
  return (
    <main style={{ maxWidth: params.has("narrow") ? 360 : 720, margin: "0 auto", padding: "28px 16px 80px" }}>
      <SurfaceActions.Provider value={actions}>
        {SAMPLES.filter((sample) => !only || sample.id === only).map((sample) => (
          <Sample key={sample.id} title={sample.title} text={sample.text} />
        ))}
      </SurfaceActions.Provider>
      {sent && (
        <pre id="sent" style={{ position: "fixed", right: 12, bottom: 12, maxWidth: 320, margin: 0, padding: "8px 10px", borderRadius: 9, font: "12px/1.5 var(--mono)", whiteSpace: "pre-wrap", color: "var(--ink)", background: "var(--bubble)" }}>
          {sent}
        </pre>
      )}
    </main>
  );
}

applyTheme(params.has("dark") ? "dark" : params.has("light") ? "light" : undefined);
document.body.style.background = "var(--content)";
document.body.style.overflow = "auto";
ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <Preview />
  </React.StrictMode>,
);
