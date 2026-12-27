package app.relay.home;

import android.content.ContentProviderClient;
import android.content.Context;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Bundle;
import android.os.DeadObjectException;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * penrose's own apps (android/apps), used without their screens: each has a content provider `<package>.tools` whose
 * `call` runs one of the app's actions (the kit's AppTools). Android starts the app for it when it is not running.
 *
 * The provider only lets in apps signed with penrose's key, and this side only calls apps signed with it, so another
 * app under one of these names is neither obeyed nor given anything.
 */
final class OwnApps {
    private OwnApps() {}

    /**
     * Each call's answer, in order; after one that failed the rest are not run, since they may have counted on it.
     * `{"ok": false, "installed": n}` when the app is older than `version`, or missing (0): nothing was run.
     */
    static JSONObject run(Context context, String pkg, long version, JSONArray calls) throws Exception {
        PackageManager pm = context.getPackageManager();
        long installed;
        try {
            installed = pm.getPackageInfo(pkg, 0).getLongVersionCode();
        } catch (PackageManager.NameNotFoundException e) {
            installed = 0;
        }
        if (installed == 0 || installed < version) return new JSONObject().put("ok", false).put("installed", installed);
        if (pm.checkSignatures(context.getPackageName(), pkg) != PackageManager.SIGNATURE_MATCH) {
            return new JSONObject().put("ok", false).put("error", pkg + " on this phone is not penrose's app: it is signed by someone else");
        }
        JSONArray answers = new JSONArray();
        try (ContentProviderClient app = awake(context, pkg + ".tools")) {
            if (app == null) return new JSONObject().put("ok", false).put("error", pkg + " offers penrose no actions");
            for (int i = 0; i < calls.length(); i++) {
                JSONObject call = calls.getJSONObject(i), answer;
                Bundle extras = new Bundle();
                JSONObject args = call.optJSONObject("args");
                extras.putString("args", args == null ? "{}" : args.toString());
                try {
                    Bundle out = app.call("action", call.getString("action"), extras);
                    String text = out == null ? null : out.getString("answer");
                    answer = text == null ? new JSONObject().put("ok", false).put("error", "the app gave no answer") : new JSONObject(text);
                } catch (DeadObjectException e) {
                    answer = new JSONObject().put("ok", false).put("error", "the app stopped during this call: whether it was done is not known");
                }
                answers.put(answer);
                if (!answer.optBoolean("ok")) break;
            }
        }
        return new JSONObject().put("ok", true).put("answers", answers);
    }

    /**
     * The app's provider, in a process that answers. Android freezes an app left alone for some minutes, and kills it
     * when a call reaches it frozen, over a connection it still counts as open. An action lost that way could not be told
     * from one that was done, so a question that changes nothing goes first; the app it finds dead is started again.
     */
    private static ContentProviderClient awake(Context context, String authority) throws Exception {
        for (int attempt = 0; ; attempt++) {
            // Unstable: when the app crashes in a call, a stable client would take this process down with it.
            ContentProviderClient app = context.getContentResolver().acquireUnstableContentProviderClient(authority);
            if (app == null) return null;
            try {
                app.getType(Uri.parse("content://" + authority));
                return app;
            } catch (DeadObjectException e) {
                app.close();
                if (attempt == 2) throw e;
            }
        }
    }
}
