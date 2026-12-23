package app.penrose.kit;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/** What the app says it can do: its assets/app.json. The one place an app's methods are described: the catalogue
 *  penrose reads, the app's screen and what a refused call answers are all made from it. */
final class Methods {
    static final class Method {
        final String name, does, takes, example;

        Method(JSONObject o) throws JSONException {
            name = o.getString("name");
            does = o.getString("description");
            takes = o.optString("args");
            example = o.has("example") ? o.getJSONObject("example").toString().replace("\\/", "/") : "{}";
        }
    }

    final String app, about, opensWith;
    final List<Method> all = new ArrayList<>();

    private static Methods read;

    private Methods(JSONObject o) throws JSONException {
        app = o.getString("name");
        about = o.getString("description");
        opensWith = o.optString("opens_with");
        JSONArray actions = o.getJSONArray("actions");
        for (int i = 0; i < actions.length(); i++) all.add(new Method(actions.getJSONObject(i)));
    }

    static synchronized Methods of(Context context) {
        if (read != null) return read;
        try (InputStream in = context.getAssets().open("app.json")) {
            byte[] bytes = new byte[in.available()];  // an asset is there whole
            int at = 0;
            for (int n; at < bytes.length && (n = in.read(bytes, at, bytes.length - at)) > 0;) at += n;
            return read = new Methods(new JSONObject(new String(bytes, 0, at, StandardCharsets.UTF_8)));
        } catch (IOException | JSONException e) {
            throw new IllegalStateException("assets/app.json", e);
        }
    }

    Method find(String name) {
        for (Method m : all) if (m.name.equals(name)) return m;
        return null;
    }

    /** How to call it right, for the end of a refusal. */
    String help(String name) {
        Method m = find(name);
        if (m != null) return m.name + " takes " + m.example + "\n" + m.takes;
        List<String> names = new ArrayList<>();
        for (Method each : all) names.add(each.name);
        return app + " has: " + String.join(", ", names);
    }
}
