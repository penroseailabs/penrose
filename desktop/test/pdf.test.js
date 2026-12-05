// A page penrose wrote, printed to a PDF (src/pdf.js). Run: npm test (in desktop/).
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const test = require("node:test");

const pdf = require("../src/pdf.js");

/** Electron, as far as printPage uses it: what each window was made with and asked to do. */
function fakeElectron({ load = async () => {}, print = async () => Buffer.from("%PDF-1.7") } = {}) {
  const made = [];
  const sessions = new Map();
  class BrowserWindow {
    constructor(options) {
      this.options = options;
      this.destroyed = false;
      this.handlers = {};
      this.webContents = {
        setWindowOpenHandler: (handler) => (this.openHandler = handler),
        on: (name, handler) => (this.handlers[name] = handler),
        printToPDF: (options) => ((this.printed = options), print()),
      };
      made.push(this);
    }
    loadURL(url) {
      this.url = url;
      return load();
    }
    isDestroyed() {
      return this.destroyed;
    }
    destroy() {
      this.destroyed = true;
    }
  }
  const session = {
    fromPartition(name) {
      if (!sessions.has(name)) {
        sessions.set(name, {
          webRequest: { onBeforeRequest: (handler) => (sessions.get(name).filter = handler) },
          setPermissionRequestHandler: (handler) => (sessions.get(name).permissions = handler),
        });
      }
      return sessions.get(name);
    },
  };
  return { BrowserWindow, session, made, sessions };
}

test("the page's session fetches nothing but what the page carries in itself", () => {
  assert.equal(pdf.mayLoad("data:image/png;base64,AAAA"), true);
  for (const url of ["https://example.com/a.png", "http://127.0.0.1:8000/api/keys", "file:///C:/Windows/win.ini",
    "ws://127.0.0.1:1", "chrome://settings", "about:blank", ""]) {
    assert.equal(pdf.mayLoad(url), false, url);
  }
});

test("a page is loaded as one data: URL that holds it whole, in any language", () => {
  const page = "<h1>Jordan Avery — résumé 日本語</h1>";
  const url = pdf.pageUrl(page);
  assert.ok(url.startsWith("data:text/html;charset=utf-8;base64,"));
  assert.equal(Buffer.from(url.split(",")[1], "base64").toString("utf8"), page);
  assert.equal(pdf.mayLoad(url), true);
});

test("a page is printed in a hidden window with scripts off, in a session that refuses requests, then closed", async () => {
  const electron = fakeElectron();
  const data = await pdf.printPage(electron, "<h1>Hello</h1>");
  assert.equal(data.toString(), "%PDF-1.7");
  const [window] = electron.made;
  const prefs = window.options.webPreferences;
  assert.equal(window.options.show, false);
  assert.deepEqual(
    [prefs.javascript, prefs.sandbox, prefs.contextIsolation, prefs.nodeIntegration, prefs.webSecurity],
    [false, true, true, false, true],
  );
  assert.ok(prefs.partition && !prefs.partition.startsWith("persist:"));
  assert.deepEqual(window.openHandler(), { action: "deny" });
  let stopped = false;
  window.handlers["will-navigate"]({ preventDefault: () => (stopped = true) });
  assert.equal(stopped, true);
  assert.equal(window.printed.preferCSSPageSize, true);
  assert.equal(window.destroyed, true);

  const guard = electron.sessions.get(prefs.partition);
  const verdict = (url) => new Promise((resolve) => guard.filter({ url }, resolve));
  assert.deepEqual(await verdict("https://example.com/track.gif"), { cancel: true });
  assert.deepEqual(await verdict("data:image/png;base64,AAAA"), { cancel: false });
  let granted = null;
  guard.permissions(null, "geolocation", (answer) => (granted = answer));
  assert.equal(granted, false);
});

test("a window is closed when the page cannot be drawn or printed, and nothing is drawn for no page or too large a one", async () => {
  for (const broken of [{ load: async () => { throw new Error("ERR_FAILED"); } }, { print: async () => { throw new Error("no printer"); } }]) {
    const electron = fakeElectron(broken);
    await assert.rejects(pdf.printPage(electron, "<p>x</p>"));
    assert.equal(electron.made[0].destroyed, true);
  }
  const electron = fakeElectron();
  await assert.rejects(pdf.printPage(electron, "   "), /no page/);
  await assert.rejects(pdf.printPage(electron, "x".repeat(pdf.MAX_HTML + 1)), /too large/);
  await assert.rejects(pdf.printPage(electron, null), /no page/);
  assert.equal(electron.made.length, 0);
});

test("a request's body is read whole, and refused once it is larger than a page may be", async () => {
  const send = (chunks, limit) => {
    const request = new EventEmitter();
    request.destroy = () => (request.destroyed = true);
    const body = pdf.readBody(request, limit);
    for (const chunk of chunks) request.emit("data", Buffer.from(chunk));
    request.emit("end");
    return body.then((text) => ({ text }), (error) => ({ error: error.message, destroyed: request.destroyed }));
  };
  assert.deepEqual(await send(["<h1>résu", "mé</h1>"], 100), { text: "<h1>résumé</h1>" });
  assert.deepEqual(await send(["12345", "678901"], 10), { error: "That page is too large to print.", destroyed: true });
});
