package app.penrose.kit;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;

import org.json.JSONObject;

import java.util.Arrays;
import java.util.Iterator;

/**
 * How penrose uses one of its own apps: a content provider whose only entry is `call`. An app extends this, says in
 * `run` what each of its actions does, and lists the provider in its manifest (android/apps/README.md). Android starts
 * the app's process when it is called and nothing comes on screen, so the app needs no service, socket or open window.
 *
 * Only penrose's home app may call it: the provider requires a permission that Android gives only to apps signed with
 * penrose's key. The home app passes on what it is asked over its own socket, which only adb and root may use.
 *
 * What the actions are, for the agent, is assets/app.json, which the build also copies into the catalogue penrose reads
 * before the app is even installed.
 */
public abstract class AppTools extends ContentProvider {
    public static final String PERMISSION = "app.penrose.permission.USE_APP_TOOLS";
    public static final String ACTION = "action", ARGS = "args", ANSWER = "answer";
    /** Of an answer: Android carries at most 1 MB between two apps, at two bytes a character. */
    private static final int MOST_CHARS = 300_000;

    /** What the caller got wrong, in words the agent can act on. Nothing was changed. */
    public static final class Refused extends Exception {
        public Refused(String why) { super(why); }
    }

    /**
     * Do one action and say what came of it, as text for the agent: the outcome in the first line, records as a Table,
     * and what it would ask next. Called on a binder thread, and by several callers at once.
     */
    protected abstract String run(String action, JSONObject args) throws Exception;

    /** Refuses an argument the action does not have, which would otherwise be left out of the answer unnoticed. */
    protected static void only(JSONObject args, String... names) throws Refused {
        for (Iterator<String> i = args.keys(); i.hasNext();) {
            String key = i.next();
            if (!Arrays.asList(names).contains(key)) {
                throw new Refused("there is no argument `" + key + "` here. It takes: " + String.join(", ", names) + ". Nothing was done");
            }
        }
    }

    @Override
    public final Bundle call(String method, String arg, Bundle extras) {
        // Android checks the provider's permission when it is opened, but documents that `call` checks nothing.
        getContext().enforceCallingOrSelfPermission(PERMISSION, "only penrose may use this");
        JSONObject answer;
        try {
            if (!ACTION.equals(method) || arg == null) throw new Refused("no such call: " + method);
            String args = extras == null ? null : extras.getString(ARGS);
            String text = run(arg, args == null || args.isEmpty() ? new JSONObject() : new JSONObject(args));
            if (text.length() > MOST_CHARS) {
                throw new Refused("the answer is too long to pass on: ask for less at once (this did run)");
            }
            answer = new JSONObject().put("ok", true).put("text", text);
        } catch (Refused e) {
            answer = failed(e.getMessage());
        } catch (Exception e) {
            answer = failed(e.getClass().getSimpleName() + ": " + e.getMessage());
        }
        Bundle out = new Bundle();
        out.putString(ANSWER, answer.toString());
        return out;
    }

    private static JSONObject failed(String why) {
        try {
            return new JSONObject().put("ok", false).put("error", why);
        } catch (org.json.JSONException e) {
            throw new IllegalStateException(e);
        }
    }

    // A provider must have these; penrose's apps are reached through `call` alone.
    @Override public boolean onCreate() { return true; }
    @Override public Cursor query(Uri u, String[] p, String s, String[] a, String o) { return null; }
    @Override public String getType(Uri u) { return null; }
    @Override public Uri insert(Uri u, ContentValues v) { return null; }
    @Override public int delete(Uri u, String s, String[] a) { return 0; }
    @Override public int update(Uri u, ContentValues v, String s, String[] a) { return 0; }
}
