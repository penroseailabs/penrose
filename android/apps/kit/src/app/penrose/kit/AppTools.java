package app.penrose.kit;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.Binder;
import android.os.Bundle;
import android.os.Process;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import org.json.JSONTokener;

import java.util.Arrays;
import java.util.Iterator;
import java.util.LinkedHashSet;
import java.util.Set;

/**
 * How penrose uses one of its own apps: a content provider whose only entry is `call`. An app extends this, says in
 * `run` what each of its actions does, and lists the provider in its manifest (android/apps/README.md). Android starts
 * the app's process when it is called and nothing comes on screen, so the app needs no service, socket or open window.
 *
 * Only penrose's home app may call it: the provider requires a permission that Android gives only to apps signed with
 * penrose's key. The home app passes on what it is asked over its own socket, which only adb and root may use.
 *
 * What the actions are, for the agent, is assets/app.json (Methods). The build copies it into the catalogue penrose
 * reads before the app is even installed, and the app's one screen (MethodScreen) shows it to an agent that operates
 * the phone. A refusal ends with how the action is called, so a caller that has read nothing gets there too.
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

    /** The list of objects an action works on, all of them or none: at least one. */
    protected static JSONArray records(JSONObject args, String name) throws Refused {
        JSONArray given = args.optJSONArray(name);
        if (given == null || given.length() == 0) throw new Refused("`" + name + "` is missing: a list with at least one object. Nothing was done");
        for (int i = 0; i < given.length(); i++) {
            if (given.optJSONObject(i) == null) throw new Refused(name + "[" + i + "] is not an object. Nothing was done");
        }
        return given;
    }

    /** The `ids` an action works on, each once: at least one. */
    protected static Set<Long> ids(JSONObject args) throws Refused {
        JSONArray given = args.optJSONArray("ids");
        if (given == null || given.length() == 0) throw new Refused("`ids` is missing: a list of ids, such as [3, 4]. Nothing was done");
        Set<Long> ids = new LinkedHashSet<>();
        for (int i = 0; i < given.length(); i++) ids.add(id(given.opt(i)));
        return ids;
    }

    /** 3, "3" and "#3" are the same record. */
    protected static long id(Object given) throws Refused {
        try {
            return Long.parseLong(String.valueOf(given).trim().replaceFirst("^#", ""));
        } catch (NumberFormatException e) {
            throw new Refused("\"" + given + "\" is not an id: a number, as shown after #. Nothing was done");
        }
    }

    @Override
    public final Bundle call(String method, String arg, Bundle extras) {
        // Android checks the provider's permission when it is opened, but documents that `call` checks nothing.
        // The app's own screen asks here too, and needs no permission for it.
        if (Binder.getCallingUid() != Process.myUid()) getContext().enforceCallingPermission(PERMISSION, "only penrose may use this");
        JSONObject answer;
        try {
            if (!ACTION.equals(method) || arg == null) throw new Refused("no such call: " + method);
            String args = extras == null ? null : extras.getString(ARGS);
            Methods.Method m = Methods.of(getContext()).find(arg);
            if (m == null) throw new Refused("there is no \"" + arg + "\" here");
            String text = run(arg, given(m, args));
            if (text.length() > MOST_CHARS) {
                throw new Refused("the answer is too long to pass on: ask for less at once (this did run)");
            }
            answer = new JSONObject().put("ok", true).put("text", text);
        } catch (Refused e) {
            answer = failed(e.getMessage() + "\n" + Methods.of(getContext()).help(arg));
        } catch (Exception e) {
            answer = failed(e.getClass().getSimpleName() + ": " + e.getMessage());
        }
        Bundle out = new Bundle();
        out.putString(ANSWER, answer.toString());
        return out;
    }

    /** The arguments as the action wants them. What can only mean one thing is taken as that: the records without the
     *  name of their list, or one record alone, for an action whose example has one list. */
    private static JSONObject given(Methods.Method m, String typed) throws Refused {
        if (typed == null || typed.trim().isEmpty()) return new JSONObject();
        try {
            JSONTokener in = new JSONTokener(typed);
            Object value = in.nextValue();
            if (!(value instanceof JSONObject) && !(value instanceof JSONArray)) throw new Refused("that is not a JSON object, so nothing was done");
            if (in.nextClean() != 0) throw new Refused("there is more after the end of the JSON, so nothing was done: send one object");
            JSONObject example = new JSONObject(m.example);
            String list = example.length() == 1 ? example.keys().next() : null;
            JSONArray items = list == null ? null : example.optJSONArray(list);
            if (value instanceof JSONArray && items != null) return new JSONObject().put(list, value);
            if (!(value instanceof JSONObject)) throw new Refused("that is not a JSON object, so nothing was done");
            JSONObject args = (JSONObject) value;
            if (items == null || args.has(list) || items.optJSONObject(0) == null) return args;
            for (Iterator<String> i = args.keys(); i.hasNext();) {
                if (items.getJSONObject(0).has(i.next())) return new JSONObject().put(list, new JSONArray().put(args));
            }
            return args;
        } catch (JSONException e) {
            throw new Refused("that is not JSON (" + e.getMessage() + "), so nothing was done");
        }
    }

    private static JSONObject failed(String why) {
        try {
            return new JSONObject().put("ok", false).put("error", why);
        } catch (JSONException e) {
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
