package app.penrose.web;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/** A page as text: one line for each thing on it that says something, its parts indented under it, and [12] in front of
 *  what can be tapped or filled. Made from what the page script reads (web.js `dump`), which also names the things. */
final class Reading {
    /** Something on the page that can be used. */
    static final class Thing {
        final int id;
        final String words, href;
        final Set<String> flags;

        Thing(int id, String words, String href, Set<String> flags) {
            this.id = id;
            this.words = words;
            this.href = href;
            this.flags = flags;
        }
    }

    private static final int DEEPEST = 6;
    private static final java.util.regex.Pattern SAYS = java.util.regex.Pattern.compile("[^\\p{P}\\p{Z}|]");
    private static final Set<String> USED = new HashSet<>(Arrays.asList("listener", "click", "checkable", "edit", "select", "adjust"));

    final List<String> lines = new ArrayList<>();
    /** It shows a field for a password. */
    boolean password;
    final Map<Integer, Thing> things = new LinkedHashMap<>();

    Reading(JSONArray nodes) {
        for (int i = 0; nodes != null && i < nodes.length(); i++) walk(nodes.optJSONObject(i), 0);
    }

    private void walk(JSONObject node, int depth) {
        if (node == null) return;
        String said = line(node);
        if (!said.isEmpty()) {
            StringBuilder b = new StringBuilder();
            for (int i = 0; i < Math.min(depth, DEEPEST); i++) b.append("  ");
            String line = b.append(said).toString();
            if (lines.isEmpty() || !lines.get(lines.size() - 1).trim().equals(said)) lines.add(line);
        }
        JSONArray kids = node.optJSONArray("c");
        for (int i = 0; kids != null && i < kids.length(); i++) walk(kids.optJSONObject(i), said.isEmpty() ? depth : depth + 1);
    }

    private String line(JSONObject node) {
        Set<String> flags = new HashSet<>();
        JSONArray given = node.optJSONArray("f");
        for (int i = 0; given != null && i < given.length(); i++) flags.add(given.optString(i));
        if (flags.contains("password")) password = true;
        boolean field = flags.contains("edit") || flags.contains("select");
        String text = one(node.optString("text")), name = one(node.optString("desc")), words;
        if (field) words = name.isEmpty() ? one(node.optString("hint")) : name;
        else if (text.contains(name)) words = text;
        else if (name.contains(text)) words = name;
        else words = text + " · " + name;
        String role = node.optString("wrole");
        if ("img".equals(role) && !words.isEmpty()) words = "(image: " + words + ")";
        if ("heading".equals(role) && !words.isEmpty()) words = "## " + words;

        boolean used = node.has("i") && !flags.contains("disabled") && (flags.stream().anyMatch(USED::contains) || node.has("href"));
        if (!used && !SAYS.matcher(words).find()) return "";  // a "|" or a bracket between two links
        if (!used) return flags.contains("disabled") && !words.isEmpty() ? words + " (not available)" : words;
        if (words.isEmpty()) words = one(node.optString("icon"));
        if (words.isEmpty() && !field) return "";
        int id = node.optInt("i");
        things.put(id, new Thing(id, words, node.optString("href"), flags));
        List<String> more = new ArrayList<>();
        if (field) more.add((flags.contains("select") ? "choose" : "field") + (text.isEmpty() ? ", empty" : ": " + text));
        if (flags.contains("checkable")) more.add(flags.contains("checked") ? "checked" : "not checked");
        if (flags.contains("selected")) more.add("selected");
        if (flags.contains("invalid")) more.add("wrong");
        for (String key : new String[]{"state", "note"}) if (!node.optString(key).isEmpty()) more.add(one(node.optString(key)));
        return "[" + id + "] " + words + (more.isEmpty() ? "" : " (" + String.join("; ", more) + ")");
    }

    static String one(String s) { return s.replaceAll("\\s+", " ").trim(); }

    /** The lines with one of `words`, each with the line before and after it; "…" where some are left out. */
    static List<String> with(List<String> lines, List<String> words) {
        boolean[] keep = new boolean[lines.size()];
        for (int i = 0; i < keep.length; i++) {
            String line = lines.get(i).toLowerCase(Locale.ROOT);
            for (String word : words) {
                if (!line.contains(word.toLowerCase(Locale.ROOT))) continue;
                for (int k = Math.max(0, i - 1); k <= Math.min(keep.length - 1, i + 1); k++) keep[k] = true;
            }
        }
        List<String> kept = new ArrayList<>();
        for (int i = 0; i < keep.length; i++) {
            if (keep[i]) kept.add(lines.get(i));
            else if (i > 0 && keep[i - 1]) kept.add("…");
        }
        return kept;
    }
}
