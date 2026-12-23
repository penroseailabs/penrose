package app.penrose.expenses;

import android.database.sqlite.SQLiteDatabase;

import app.penrose.kit.AppTools;
import app.penrose.kit.Table;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.time.DateTimeException;
import java.time.LocalDate;
import java.time.YearMonth;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * What penrose can do here: the actions of assets/app.json. Every answer is text for the agent: what was done or found
 * in the first line, then a line a spend, and after a write the totals it left, so nothing has to be asked again.
 */
public final class ExpenseActions extends AppTools {
    private static final int PAGE = 50, LONGEST_PAGE = 500, REMOVED_SHOWN = 10;

    @Override
    protected String run(String action, JSONObject args) throws Exception {
        SpendStore store = SpendStore.of(getContext());
        switch (action) {
            case "add": return add(store, args);
            case "list": return list(store, args);
            case "change": return change(store, args);
            case "remove": return remove(store, args);
            case "restore": return restore(store, args);
            case "query": return query(store, args);
            default: throw new Refused("Expenses has no action \"" + action + "\". It has: add, list, change, remove, restore, query");
        }
    }

    // --- writing: all of a call or none of it --------------------------------------------------------------------

    /** Two alike in one call are two spends; one recorded before from the same source is not added again. */
    private String add(SpendStore store, JSONObject args) throws Exception {
        only(args, "spends", "again");
        JSONArray given = objects(args, "add");
        boolean again = args.optBoolean("again");
        List<SpendStore.Spend> added = new ArrayList<>(), already = new ArrayList<>();
        StringBuilder alike = new StringBuilder();
        SQLiteDatabase db = store.getWritableDatabase();
        db.beginTransaction();
        try {
            long last = store.latest();
            for (int i = 0; i < given.length(); i++) {
                SpendStore.Spend s = new SpendStore.Spend();
                fill(store, s, given.getJSONObject(i), "spends[" + i + "]", "recorded");
                SpendStore.Spend same = again ? null : store.same(s, last);
                if (same != null) {
                    already.add(same);
                    continue;
                }
                SpendStore.Spend twin = store.alike(s, last);
                store.save(db, s);  // at once, so the next one takes over its spelling of a new ledger
                if (twin != null) {
                    alike.append("\n#").append(s.id).append(" looks like #").append(twin.id).append(", added earlier (same day, name and amount): fine when it was spent twice, else remove #")
                        .append(s.id);
                }
                added.add(s);
            }
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
        StringBuilder out = new StringBuilder();
        if (!added.isEmpty()) {
            store.changed();
            out.append("Added just now, by this call: ").append(count(added.size())).append(", ").append(sum(SpendStore.sums(added)))
                .append('\n').append(table(added)).append(alike);
        }
        if (!already.isEmpty()) {
            out.append(out.length() == 0 ? "" : "\n").append("NOT added, already here from the same source, day and amount")
                .append(" (if it is a second one, add it with again: true):\n").append(table(already));
        }
        return out.append('\n').append(totals(store, added.isEmpty() ? already : added)).toString();
    }

    private String change(SpendStore store, JSONObject args) throws Exception {
        only(args, "spends");
        JSONArray given = objects(args, "change");
        Table table = new Table("id", "day", "what", "amount", "category", "ledger", "paid_by", "note", "source", "was");
        List<SpendStore.Spend> touched = new ArrayList<>();
        SQLiteDatabase db = store.getWritableDatabase();
        db.beginTransaction();
        try {
            for (int i = 0; i < given.length(); i++) {
                JSONObject set = new JSONObject(given.getJSONObject(i).toString());
                String where = "spends[" + i + "]";
                if (!set.has("id")) throw new Refused(where + " needs `id`: the spend's number, as list shows it. Nothing was changed");
                SpendStore.Spend before = there(store, id(set.remove("id")), false), s = there(store, before.id, false);
                if (set.length() == 0) throw new Refused(where + " names no field to change. Nothing was changed");
                fill(store, s, set, where, "changed");
                store.save(db, s);
                touched.add(before);
                touched.add(s);
                table.row("#" + s.id, s.day, s.what, s.money(), s.category, s.ledger, s.payer(), s.note, s.source, was(before, s));
            }
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
        store.changed();
        return "Changed just now, by this call: " + count(given.length()) + "\n" + table + "\n" + totals(store, touched);
    }

    private String remove(SpendStore store, JSONObject args) throws Exception {
        List<SpendStore.Spend> spends = named(store, args, false);
        store.remove(ids(spends), false);
        return "Removed just now, by this call: " + count(spends.size()) + " (restore with the same ids puts back)\n" + table(spends) + "\n"
            + totals(store, spends);
    }

    private String restore(SpendStore store, JSONObject args) throws Exception {
        List<SpendStore.Spend> spends = named(store, args, true);
        store.remove(ids(spends), true);
        return "Put back just now, by this call: " + count(spends.size()) + "\n" + table(spends) + "\n" + totals(store, spends);
    }

    // --- reading -------------------------------------------------------------------------------------------------

    /** The totals and breakdowns of everything that matches, then one page of it. */
    private String list(SpendStore store, JSONObject args) throws Exception {
        only(args, "month", "from", "to", "category", "ledger", "paid_by", "text", "limit", "page");
        SpendStore.Filter f = new SpendStore.Filter();
        List<String> asked = new ArrayList<>();
        for (String key : new String[]{"month", "from", "to", "category", "ledger", "paid_by", "text"}) {
            String value = args.isNull(key) ? "" : args.optString(key).trim();
            if (value.isEmpty()) continue;
            asked.add(key + " " + value);
            try {
                switch (key) {
                    case "month": f = SpendStore.Filter.month(YearMonth.parse(value)); break;
                    case "from": f.from = LocalDate.parse(value).toString(); break;
                    case "to": f.to = LocalDate.parse(value).toString(); break;
                    case "category": f.category = value; break;
                    case "ledger": f.ledger = value; break;
                    case "paid_by": f.paidBy = SpendStore.payer(value); break;
                    default: f.text = value;
                }
            } catch (DateTimeException e) {
                throw new Refused("`" + key + "` \"" + value + "\" is not a date: a month is YYYY-MM, a day YYYY-MM-DD");
            }
        }
        String matching = asked.isEmpty() ? "" : " for " + String.join(", ", asked);
        List<SpendStore.Sum> sums = store.sums(f, null);
        int all = 0;
        for (SpendStore.Sum s : sums) all += s.count;
        if (all == 0) return none(store, matching) + removed(store, f);

        String[] days = store.days(f);
        StringBuilder out = new StringBuilder(count(all)).append(matching).append(days[0].equals(days[1]) ? ", all on " + days[0] : ", " + days[0] + " to " + days[1]);
        out.append("\ntotal: ").append(sum(sums));
        if (f.category == null) groups(out, store, f, "category", 1);
        if (f.ledger == null) groups(out, store, f, "ledger", 2);
        if (f.paidBy == null) groups(out, store, f, "paid_by", 2);
        groups(out, store, f, "month", 2);

        int limit = Math.max(0, Math.min(LONGEST_PAGE, args.optInt("limit", PAGE))), page = Math.max(1, args.optInt("page", 1));
        if (limit == 0) return out + removed(store, f);
        int pages = (all + limit - 1) / limit;
        if (page > pages) throw new Refused("there is no page " + page + ": " + count(all) + " make " + pages + " of " + limit);
        List<SpendStore.Spend> shown = store.spends(f, limit, (page - 1) * limit);
        out.append('\n').append(table(shown));
        if (pages > 1) {
            out.append("\npage ").append(page).append(" of ").append(pages);
            if (page < pages) out.append("; older ones: the same list with page: ").append(page + 1);
        }
        return out + removed(store, f);
    }

    /** A line with the spends taken out that would match too, the latest first, so that one can be put back; or "". */
    private static String removed(SpendStore store, SpendStore.Filter f) {
        f.removed = true;
        int all = 0;
        for (SpendStore.Sum s : store.sums(f, null)) all += s.count;
        if (all == 0) return "";
        StringBuilder b = new StringBuilder("\nremoved earlier, not counted above (restore puts back): ");
        String between = "";
        for (SpendStore.Spend s : store.spends(f, REMOVED_SHOWN, 0)) {
            b.append(between).append('#').append(s.id).append(' ').append(s.what).append(' ').append(s.money()).append(' ').append(s.day);
            between = ", ";
        }
        return b.append(all > REMOVED_SHOWN ? " and " + (all - REMOVED_SHOWN) + " more" : "").toString();
    }

    /** Nothing under a name nobody used: say which names there are. */
    private static String none(SpendStore store, String matching) {
        SpendStore.Filter every = new SpendStore.Filter();
        List<SpendStore.Sum> sums = store.sums(every, null);
        if (sums.isEmpty()) return "No spends: nothing is recorded in Expenses yet";
        StringBuilder out = new StringBuilder("No spends").append(matching).append(". Recorded here:");
        String[] days = store.days(every);
        out.append("\ndays: ").append(days[0]).append(" to ").append(days[1]);
        out.append("\ncategories: ").append(String.join(", ", store.used("category")));
        if (!store.used("ledger").isEmpty()) out.append("\nledgers: ").append(String.join(", ", store.used("ledger")));
        if (!store.used("paid_by").isEmpty()) out.append("\npaid by others: ").append(String.join(", ", store.used("paid_by")));
        return out.toString();
    }

    private String query(SpendStore store, JSONObject args) throws Exception {
        only(args, "sql");
        return store.query(args.optString("sql"));
    }

    // --- words ---------------------------------------------------------------------------------------------------

    private static String count(int n) { return n == 1 ? "1 spend" : n + " spends"; }

    private static String table(List<SpendStore.Spend> spends) {
        Table t = new Table("id", "day", "what", "amount", "category", "ledger", "paid_by", "note", "source");
        boolean others = false;  // the payer is only worth a column when somebody else paid one of them
        for (SpendStore.Spend s : spends) others |= !s.paidBy.isEmpty();
        for (SpendStore.Spend s : spends) {
            t.row("#" + s.id, s.day, s.what, s.money(), s.category, s.ledger, others ? s.payer() : "", s.note, s.source);
        }
        return t.toString();
    }

    /** What each changed field held before. */
    private static String was(SpendStore.Spend before, SpendStore.Spend after) {
        String[][] fields = {{"day", before.day, after.day}, {"what", before.what, after.what},
            {"amount", before.money(), after.money()}, {"category", before.category, after.category},
            {"ledger", before.ledger, after.ledger}, {"paid_by", before.payer(), after.payer()},
            {"note", before.note, after.note}, {"source", before.source, after.source}};
        StringBuilder b = new StringBuilder();
        for (String[] f : fields) {
            if (!f[1].equals(f[2])) b.append(b.length() == 0 ? "" : ", ").append(f[0]).append(' ').append(f[1].isEmpty() ? "empty" : f[1]);
        }
        return b.length() == 0 ? "the same" : b.toString();
    }

    /** What the months and ledgers of these spends come to now. */
    private static String totals(SpendStore store, List<SpendStore.Spend> of) {
        Set<String> months = new LinkedHashSet<>(), ledgers = new LinkedHashSet<>();
        for (SpendStore.Spend s : of) {
            months.add(s.day.substring(0, 7));
            if (!s.ledger.isEmpty()) ledgers.add(s.ledger);
        }
        StringBuilder b = new StringBuilder("Totals now:");
        for (String month : months) b.append("\nmonth ").append(month).append(": ").append(sum(store.sums(SpendStore.Filter.month(YearMonth.parse(month)), null)));
        for (String ledger : ledgers) {
            SpendStore.Filter f = new SpendStore.Filter();
            f.ledger = ledger;
            b.append("\nledger ").append(ledger).append(": ").append(sum(store.sums(f, null)));
        }
        return b.toString();
    }

    /** "by category: Home 40.10 USD (1), Other 8.20 USD (1) + 500 JPY (1)", when there are at least `least` groups. */
    private static void groups(StringBuilder out, SpendStore store, SpendStore.Filter f, String by, int least) {
        Map<String, List<SpendStore.Sum>> groups = new LinkedHashMap<>();
        for (SpendStore.Sum s : store.sums(f, by)) groups.computeIfAbsent(s.name, k -> new ArrayList<>()).add(s);
        if (groups.size() < least) return;
        out.append("\nby ").append(by).append(": ");
        String between = "";
        for (Map.Entry<String, List<SpendStore.Sum>> g : groups.entrySet()) {
            out.append(between).append(g.getKey()).append(' ').append(sum(g.getValue()));
            between = ", ";
        }
    }

    /** "412.50 USD (9)", the count in brackets, currencies side by side. */
    private static String sum(List<SpendStore.Sum> sums) {
        StringBuilder b = new StringBuilder();
        for (SpendStore.Sum s : sums) b.append(b.length() == 0 ? "" : " + ").append(s.amount()).append(" (").append(s.count).append(')');
        return b.length() == 0 ? "nothing" : b.toString();
    }

    // --- what was given ------------------------------------------------------------------------------------------

    private static JSONArray objects(JSONObject args, String action) throws Refused {
        JSONArray given = args.optJSONArray("spends");
        if (given == null || given.length() == 0) throw new Refused(action + " needs `spends`: a list with at least one object");
        for (int i = 0; i < given.length(); i++) {
            if (given.optJSONObject(i) == null) throw new Refused("spends[" + i + "] is not an object");
        }
        return given;
    }

    private static void fill(SpendStore store, SpendStore.Spend s, JSONObject given, String where, String done) throws Refused {
        try {
            store.fill(s, given);
        } catch (Refused e) {
            throw new Refused(where + ": " + e.getMessage() + ". Nothing was " + done);
        }
    }

    /** The spends whose `ids` were given, each once. */
    private static List<SpendStore.Spend> named(SpendStore store, JSONObject args, boolean removed) throws Refused, JSONException {
        only(args, "ids");
        JSONArray given = args.optJSONArray("ids");
        if (given == null || given.length() == 0) throw new Refused("`ids` is missing: a list of spend ids, such as [3, 4]");
        Map<Long, SpendStore.Spend> out = new LinkedHashMap<>();
        for (int i = 0; i < given.length(); i++) {
            SpendStore.Spend s = there(store, id(given.get(i)), removed);
            out.put(s.id, s);
        }
        return new ArrayList<>(out.values());
    }

    private static long[] ids(List<SpendStore.Spend> spends) {
        long[] ids = new long[spends.size()];
        for (int i = 0; i < ids.length; i++) ids[i] = spends.get(i).id;
        return ids;
    }

    /** 3, "3" and "#3" are the same spend. */
    private static long id(Object given) throws Refused {
        try {
            return Long.parseLong(String.valueOf(given).trim().replaceFirst("^#", ""));
        } catch (NumberFormatException e) {
            throw new Refused("\"" + given + "\" is not a spend's id: a number, as list shows it. Nothing was changed");
        }
    }

    private static SpendStore.Spend there(SpendStore store, long id, boolean removed) throws Refused {
        SpendStore.Spend s = store.spend(id, removed);
        if (s != null) return s;
        boolean other = store.spend(id, !removed) != null;
        String why = !other ? " does not exist: list shows the ids" : removed ? " is not removed, it is in the list" : " is removed already";
        throw new Refused("spend #" + id + why + ". Nothing was changed" + (removed ? removed(store, new SpendStore.Filter()) : ""));
    }
}
