// A page penrose wrote, printed to a PDF: the orchestrator's write_file with a .pdf name (backend/app/attachments.py
// pdf_of) sends the page here through the control server (main.js startControl, POST /pdf).
//
// The page is a model's own HTML, so it is drawn where it can do nothing: a hidden window of its own, in a session
// of its own that keeps nothing, with scripts off, every network and file request refused (only what the page
// carries inline, data:, is drawn), no navigation and no new windows.

const PARTITION = "written-pdf"; // no "persist:" prefix: in memory only
const MAX_HTML = 1_400_000; // bytes of page; as base64 in a data: URL that stays under Chromium's 2 MB for one URL
const TIMEOUT_MS = 20_000;
const PAPER = "Letter"; // the page's own `@page { size: ... }` wins (preferCSSPageSize)

/** The page as the one URL the window loads: nothing on disk, no origin of its own. */
function pageUrl(html) {
  return `data:text/html;charset=utf-8;base64,${Buffer.from(html, "utf8").toString("base64")}`;
}

/** What the page's session may fetch: nothing but what the page carries in itself. */
function mayLoad(url) {
  return String(url).startsWith("data:");
}

let guarded = null;
function guardedSession(session) {
  if (guarded) return guarded;
  guarded = session.fromPartition(PARTITION);
  guarded.webRequest.onBeforeRequest((details, callback) => callback({ cancel: !mayLoad(details.url) }));
  guarded.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  return guarded;
}

function within(promise, ms, what) {
  let timer;
  const late = new Promise((_resolve, reject) => {
    timer = setTimeout(() => reject(new Error(`${what} took too long.`)), ms);
  });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

/** The page `html` (a string) as a PDF (a Buffer). `electron` is `{ BrowserWindow, session }`. */
async function printPage(electron, html) {
  if (typeof html !== "string" || !html.trim()) throw new Error("There is no page to print.");
  if (Buffer.byteLength(html, "utf8") > MAX_HTML) throw new Error("That page is too large to print.");
  guardedSession(electron.session);
  const window = new electron.BrowserWindow({
    show: false,
    width: 816, // Letter at 96 px to the inch
    height: 1056,
    webPreferences: {
      partition: PARTITION,
      javascript: false,
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webSecurity: true,
      spellcheck: false,
    },
  });
  try {
    window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    window.webContents.on("will-navigate", (event) => event.preventDefault());
    await within(window.loadURL(pageUrl(html)), TIMEOUT_MS, "Drawing the page");
    return await within(
      window.webContents.printToPDF({ printBackground: true, pageSize: PAPER, preferCSSPageSize: true }),
      TIMEOUT_MS,
      "Printing the page",
    );
  } finally {
    if (!window.isDestroyed()) window.destroy();
  }
}

/** A request's body as text, refused past `limit` bytes. */
function readBody(request, limit = MAX_HTML) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    request.on("data", (chunk) => {
      size += chunk.length;
      if (size > limit) {
        reject(new Error("That page is too large to print."));
        request.destroy();
        return;
      }
      chunks.push(chunk);
    });
    request.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    request.on("error", reject);
  });
}

module.exports = { MAX_HTML, mayLoad, pageUrl, printPage, readBody };
