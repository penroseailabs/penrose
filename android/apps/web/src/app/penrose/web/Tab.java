package app.penrose.web;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/** One page in a hidden tab of Chrome: in no tab strip, never on screen, with the user's cookies and sign-ins. It is gone
 *  when its connection to Chrome closes. */
final class Tab {
    private static final long LOAD_MS = 12_000, STEP_MS = 400, READ_MS = 10_000;
    /** Tall, so that what loads as a page scrolls is loaded; a tablet's width, as a page folds its sections on a phone's.
     *  Not `mobile`: a hidden tab takes a mouse, and no touch. */
    private static final String VIEW = "{\"width\":820,\"height\":4000,\"deviceScaleFactor\":1,\"mobile\":false}";
    /** A link or script that would open another tab opens it here: a new tab would come on the user's screen. */
    private static final String STAY = "(function(){window.open=function(u){if(u)location.href=u;return window};"
        + "document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('a[target],area[target],form[target]');"
        + "if(a)a.target='_self'},true)})()";
    /** A page's text has stood still when this many looks in a row found it as long, and longer than a page that only says it loads. */
    private static final int STILL = 4, SOME = 200;
    private static final String LENGTH = "document.body?document.body.innerText.length:0";
    /** A passkey or a Google account is chosen on a screen of Google's, which has no page to be shown over here: it comes up over
     *  whatever the phone shows, or Android keeps it behind and the page waits for good. So the page is told no at once, as when
     *  a person closes it, and the answer says where it works (WebActions.SIGN_IN). Passwords are typed as in any field. */
    private static final String NO_SHEETS = "(function(){try{var c=navigator.credentials;if(!c)return;['get','create'].forEach(function(n){"
        + "Object.defineProperty(c,n,{configurable:true,value:function(o){if(!o||o.mediation!=='conditional')window.__asksToSignIn=true;"
        + "return Promise.reject(new DOMException('The operation was not allowed.','NotAllowedError'))}})})}catch(e){}})()";
    private static final String UNFOLD = "document.querySelectorAll('details:not([open])').forEach(function(d){d.open=true})";
    /** Until the page stops changing: 0.6 s without a change, 5 s at most. */
    private static final String QUIET = "new Promise(function(done){var t,o=new MutationObserver(function(){clearTimeout(t);t=setTimeout(end,600)});"
        + "function end(){o.disconnect();clearTimeout(t);clearTimeout(m);done(1)}var m=setTimeout(end,5000);t=setTimeout(end,900);"
        + "o.observe(document,{childList:true,subtree:true,attributes:true,characterData:true})})";

    private static String page, consent;

    final int number;
    String address, title = "";
    Reading seen;
    String dialog;
    /** The page asks for a password, a passkey or an account. */
    boolean signIn;
    private String epoch = "";
    private final Cdp chrome;
    private final SharedPreferences mine;
    private String target, session;
    // What Chrome says of the page as it loads, from the connection's thread.
    private boolean loading, parsed, loaded, idle, settled;

    Tab(int number, String address, Cdp chrome, SharedPreferences mine) {
        this.number = number;
        this.mine = mine;
        this.address = address;
        this.chrome = chrome;
    }

    static synchronized void scripts(Context context) throws IOException {
        if (page != null) return;
        consent = asset(context, "autoconsent.js");
        page = asset(context, "web.js").trim().replaceFirst(";$", "");
    }

    private static String asset(Context context, String name) throws IOException {
        try (InputStream in = context.getAssets().open(name)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] some = new byte[1 << 16];
            for (int n; (n = in.read(some)) > 0;) out.write(some, 0, n);
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    /** Opens the tab and loads the page. Null, or why there is nothing to read. */
    String load() throws Cdp.Failed, JSONException {
        target = hidden(chrome);
        mine.edit().putBoolean(target, true).apply();
        session = chrome.call(null, "Target.attachToTarget", json("targetId", target, "flatten", true), 5000).getString("sessionId");
        chrome.listen(session, this::event);
        send("Page.enable", null);
        send("Page.setLifecycleEventsEnabled", json("enabled", true));
        send("Emulation.setDeviceMetricsOverride", new JSONObject(VIEW));
        send("Emulation.setFocusEmulationEnabled", json("enabled", true));
        send("Page.setDownloadBehavior", json("behavior", "deny"));  // a link to a file must not leave it on the phone
        send("Page.addScriptToEvaluateOnNewDocument", json("source", STAY));
        send("Page.addScriptToEvaluateOnNewDocument", json("source", NO_SHEETS));
        send("Page.addScriptToEvaluateOnNewDocument", json("source", consent));  // cookie banners are refused
        return go(address);
    }

    private String go(String to) throws Cdp.Failed, JSONException {
        synchronized (this) { loading = true; parsed = loaded = idle = settled = false; }
        long until = SystemClock.elapsedRealtime() + LOAD_MS;
        String error;
        try {
            error = chrome.call(session, "Page.navigate", json("url", to), LOAD_MS).optString("errorText");
        } catch (Cdp.Failed e) {
            if (e.gone) throw e;
            error = "the site did not answer in " + LOAD_MS / 1000 + " s";
        }
        if (error.contains("ERR_ABORTED")) return "not a web page: a file to download, or the site ended the load";
        if (!error.isEmpty()) return "it did not load: " + error.replace("net::", "");
        waited(until);
        return null;
    }

    /** Until the page has loaded and its own requests have ended, or its text has stood still: adverts go on loading long
     *  after what a page says is there. */
    private void waited(long until) throws Cdp.Failed {
        synchronized (this) {
            for (long left; !loaded && !parsed && (left = until - SystemClock.elapsedRealtime()) > 0;) pause(left);
        }
        long last = -1;
        for (int still = 0; still < STILL && SystemClock.elapsedRealtime() < until;) {
            synchronized (this) {
                if (loaded && idle) return;
                pause(STEP_MS);
            }
            long now;
            try {
                now = chrome.call(session, "Runtime.evaluate", json("expression", LENGTH, "returnByValue", true), 2000).getJSONObject("result").optLong("value");
            } catch (Cdp.Failed e) {
                if (e.gone) throw e;
                now = -1;  // busy, or between two pages
            } catch (JSONException e) {
                now = -1;
            }
            still = now == last && now > SOME ? still + 1 : 0;
            last = now;
            if (still == STILL) settled = true;
        }
    }

    private void pause(long ms) {
        try {
            wait(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private void event(String method, JSONObject p) {
        if (method.equals("Page.javascriptDialogOpening")) {
            // Nobody is here to answer: a page that only tells or asks to leave goes on, a question is answered no.
            String type = p.optString("type");
            dialog = p.optString("message");
            new Thread(() -> {
                try {
                    chrome.call(session, "Page.handleJavaScriptDialog", json("accept", type.equals("alert") || type.equals("beforeunload")), 3000);
                } catch (Cdp.Failed e) {
                    // the page left with its question
                }
            }).start();
            return;
        }
        synchronized (this) {
            switch (method) {
                case "Page.frameStartedNavigating":
                case "Page.frameRequestedNavigation":
                case "Page.frameStartedLoading":
                    if (!p.optString("frameId").equals(target)) return;  // a page's own frame has its tab's id
                    loading = true;
                    parsed = loaded = idle = settled = false;
                    break;
                case "Page.domContentEventFired": parsed = true; break;
                case "Page.loadEventFired": loaded = true; loading = false; break;
                case "Page.lifecycleEvent":
                    if (p.optString("frameId").equals(target) && p.optString("name").equals("networkIdle")) idle = true;
                    break;
                default: return;
            }
            notifyAll();
        }
    }

    /** Reads the page as it is. Null, or why it cannot be read. */
    String read() throws Cdp.Failed, JSONException {
        evaluate(UNFOLD, 3000);
        Object got = script("dump({scope:'page',listeners:typeof getEventListeners==='function'?getEventListeners:null})", READ_MS);
        if (!(got instanceof JSONObject) || ((JSONObject) got).has("error")) return "the page could not be read";
        JSONObject d = (JSONObject) got;
        if (d.optString("url").startsWith("chrome-error:")) return "it did not load";
        epoch = d.optString("epoch");
        address = d.optString("url", address);
        title = Reading.one(d.optString("title"));
        seen = new Reading(d.optJSONArray("nodes"));
        signIn = seen.password || Boolean.TRUE.equals(evaluate("window.__asksToSignIn===true", 2000));
        return null;
    }

    boolean stillLoading() { synchronized (this) { return !loaded && !settled; } }

    /** After something was done on the page: until it has loaded what that asked for, or stopped changing. */
    void settle() throws Cdp.Failed {
        SystemClock.sleep(250);
        boolean moving;
        synchronized (this) { moving = loading; }
        if (!moving) {
            try {
                chrome.call(session, "Runtime.evaluate", json("expression", QUIET, "awaitPromise", true, "returnByValue", true), 7000);
            } catch (Cdp.Failed e) {
                if (e.gone) throw e;  // else the page left while it was asked
            }
            synchronized (this) { moving = loading; }
        }
        if (moving) waited(SystemClock.elapsedRealtime() + LOAD_MS);
    }

    /** Null, or why the thing could not be tapped. A real press of the mouse, where the page says it would hit. */
    String tap(int id) throws Cdp.Failed, JSONException {
        JSONObject at = act(id, "prepare", null);
        if (at.optBoolean("ok") && at.optBoolean("file")) return "it asks for a file: a step on the phone gives one";
        if (at.optBoolean("ok") && at.optBoolean("scrolled")) {
            SystemClock.sleep(180);
            at = act(id, "prepare", null);
        }
        if (!at.optBoolean("ok")) return at.optString("error");
        JSONObject view = at.getJSONObject("vv");
        double x = at.getDouble("x") - view.getDouble("x"), y = at.getDouble("y") - view.getDouble("y");
        for (String type : new String[]{"mousePressed", "mouseReleased"}) {
            send("Input.dispatchMouseEvent", json("type", type, "x", x, "y", y, "button", "left", "clickCount", 1));
        }
        SystemClock.sleep(120);
        synchronized (this) { if (loading) return null; }
        JSONObject heard = act(id, "delivered", null);
        // The page is there and heard no press, so doing it by script cannot do it twice.
        if (heard.optBoolean("ok") && !heard.optBoolean("delivered") && !act(id, "click", null).optBoolean("ok")) return "the tap did not reach it";
        return null;
    }

    /** Null, or why the text is not in the field. What it held is replaced. */
    String type(int id, String text) throws Cdp.Failed, JSONException {
        JSONObject field = act(id, "field", json("at", "all"));
        if (field.optBoolean("ok") && !field.optBoolean("focused") && !field.optBoolean("whole")) {
            tap(id);  // a page that opens a field of its own over it
            SystemClock.sleep(150);
            field = act(id, "field", json("at", "all"));
        }
        if (!field.optBoolean("ok")) return field.optString("error");
        if (field.optBoolean("whole") || !field.optBoolean("focused")) {
            JSONObject set = act(id, "set_text", json("text", text));
            return set.optBoolean("ok") ? null : set.optString("error");
        }
        if (text.isEmpty()) key("Backspace", 8, null);
        else send("Input.insertText", json("text", text));
        SystemClock.sleep(80);
        JSONObject now = act(id, "readback", json("n", text.length()));
        if (now.optBoolean("ok") && !text.isEmpty() && now.optInt("len") == 0) return "the field stayed empty";
        return null;
    }

    void enter() throws Cdp.Failed { key("Enter", 13, "\r"); }

    private void key(String name, int code, String text) throws Cdp.Failed {
        JSONObject down = json("type", text == null ? "rawKeyDown" : "keyDown", "key", name, "code", name, "windowsVirtualKeyCode", code);
        if (text != null) put(down, "text", text);
        send("Input.dispatchKeyEvent", down);
        send("Input.dispatchKeyEvent", json("type", "keyUp", "key", name, "code", name, "windowsVirtualKeyCode", code));
    }

    /** Null, or why the option was not chosen. A list the page draws itself is opened and tapped, as a person would. */
    String choose(int id, String option) throws Cdp.Failed, JSONException {
        JSONObject r = act(id, "select", json("text", option));
        for (int i = 0; i < 2 && (r.optBoolean("open") || r.has("pick")); i++) {
            String why = tap(r.has("pick") ? r.getInt("pick") : id);
            if (why != null) return why;
            if (r.has("pick")) return null;
            SystemClock.sleep(400);
            r = act(id, "select", json("text", option));
        }
        return r.optBoolean("ok") ? null : r.optString("error", "it has no such option");
    }

    /** The whole address of a link, where the page script gave its first 100 characters; null when it is not found. */
    String link(String shown) throws Cdp.Failed, JSONException {
        Object got = evaluate("(function(w){var a=[].slice.call(document.querySelectorAll('a[href],area[href]')).find(function(a){try{var u=new URL(a.href,document.baseURI),"
            + "s=(u.origin!==location.origin?u.origin:'')+u.pathname+u.search;return (s.length>100?s.slice(0,100)+'\\u2026':s)===w}catch(e){return false}});return a?a.href:null})("
            + JSONObject.quote(shown) + ")", 3000);
        return got instanceof String ? (String) got : null;
    }

    void close() {
        if (session != null) chrome.forget(session);
        try {
            if (target != null) chrome.call(null, "Target.closeTarget", json("targetId", target), 2000);
            if (target != null) mine.edit().remove(target).apply();
        } catch (Cdp.Failed e) {
            // gone with its connection, or closed by the next `sweep`
        }
    }

    /** Closes the pages an earlier run of this app left: an older Chrome (124) keeps a hidden page whose connection ended. */
    static void sweep(Cdp chrome, SharedPreferences mine) {
        for (String target : mine.getAll().keySet()) {
            try {
                chrome.call(null, "Target.closeTarget", json("targetId", target), 2000);
            } catch (Cdp.Failed e) {
                // closed already
            }
        }
        mine.edit().clear().apply();
    }

    private JSONObject act(int id, String what, JSONObject args) throws Cdp.Failed, JSONException {
        Object got = script("act(" + JSONObject.quote(epoch) + "," + id + "," + JSONObject.quote(what) + "," + (args == null ? "{}" : args) + ")", 6000);
        if (!(got instanceof JSONObject)) return json("ok", false, "error", "the page did not answer");
        JSONObject r = (JSONObject) got;
        if ("stale handle".equals(r.optString("error"))) put(r, "error", "it is no longer on the page: read the page again");
        return r;
    }

    /** A call of the page script, which is sent along only to a page that does not have it yet. */
    private Object script(String call, long ms) throws Cdp.Failed, JSONException {
        Object got = evaluate("window.__relay?window.__relay." + call + ":'no script'", ms);
        return "no script".equals(got) ? evaluate("(" + page + ")." + call, ms) : got;
    }

    private Object evaluate(String expression, long ms) throws Cdp.Failed, JSONException {
        // includeCommandLineAPI: getEventListeners, by which the page script sees what a page made tappable.
        JSONObject r = chrome.call(session, "Runtime.evaluate", json("expression", expression, "returnByValue", true, "includeCommandLineAPI", true), ms);
        return r.has("exceptionDetails") ? null : r.getJSONObject("result").opt("value");
    }

    private void send(String method, JSONObject params) throws Cdp.Failed { chrome.call(session, method, params, 5000); }

    /** A hidden tab. Chrome makes one only while it has a tab loaded: with none, a new-tab page is opened behind first. */
    private static String hidden(Cdp chrome) throws Cdp.Failed, JSONException {
        JSONObject asked = json("url", "about:blank", "background", true, "hidden", true);
        synchronized (Tab.class) {
            try {
                return chrome.call(null, "Target.createTarget", asked, 5000).getString("targetId");
            } catch (Cdp.Failed e) {
                if (e.gone || !e.getMessage().contains("Hidden target")) throw e;
            }
            chrome.call(null, "Target.createTarget", json("url", "chrome-native://newtab/", "background", true), 5000);
            return chrome.call(null, "Target.createTarget", asked, 5000).getString("targetId");
        }
    }

    static JSONObject json(Object... pairs) {
        JSONObject o = new JSONObject();
        for (int i = 0; i < pairs.length; i += 2) put(o, (String) pairs[i], pairs[i + 1]);
        return o;
    }

    private static void put(JSONObject o, String key, Object value) {
        try {
            o.put(key, value);
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
    }
}
