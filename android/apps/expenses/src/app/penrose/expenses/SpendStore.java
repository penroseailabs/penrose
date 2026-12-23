package app.penrose.expenses;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteException;
import android.database.sqlite.SQLiteOpenHelper;
import android.net.Uri;
import android.os.CancellationSignal;
import android.os.Handler;
import android.os.HandlerThread;

import app.penrose.kit.AppTools.Refused;
import app.penrose.kit.Table;

import org.json.JSONObject;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.time.LocalDate;
import java.time.YearMonth;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Currency;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * The spends, in one SQLite table: the screen and penrose's actions both work through here, so they always agree.
 * Amounts are whole numbers of the currency's smallest unit (cents, yen), so sums are exact; `digits` says where the
 * point goes. A removed spend keeps its row, so it can be put back. The view `spends` is what `query` reads.
 */
final class SpendStore extends SQLiteOpenHelper {
    static final Uri CHANGED = Uri.parse("content://app.penrose.expenses.tools/spends");
    static final String[] CATEGORIES = {"Groceries", "Eating out", "Transport", "Home", "Bills", "Health", "Shopping",
        "Travel", "Fun", "Other"};
    /** A spend's fields, as the actions name them. */
    static final List<String> FIELDS = Arrays.asList("what", "amount", "currency", "day", "category", "ledger", "paid_by", "note", "source");
    /** Who paid when nobody else is named. */
    static final String USER = "user";
    private static final String PAYER = "CASE paid_by WHEN '' THEN '" + USER + "' ELSE paid_by END";
    private static final int QUERY_ROWS = 500;
    private static final long QUERY_MS = 5_000;
    private static final String AMOUNT =
        "minor / CASE digits WHEN 0 THEN 1.0 WHEN 1 THEN 10.0 WHEN 2 THEN 100.0 WHEN 3 THEN 1000.0 ELSE 10000.0 END";

    private static SpendStore only;
    private final Context context;

    static synchronized SpendStore of(Context context) {
        if (only == null) only = new SpendStore(context.getApplicationContext());
        return only;
    }

    private SpendStore(Context context) {
        super(context, "expenses.db", null, 1);
        this.context = context;
    }

    @Override
    public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE expenses(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, what TEXT NOT NULL,"
            + " minor INTEGER NOT NULL, digits INTEGER NOT NULL, currency TEXT NOT NULL, category TEXT NOT NULL,"
            + " ledger TEXT NOT NULL DEFAULT '', paid_by TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',"
            + " source TEXT NOT NULL DEFAULT '', added INTEGER NOT NULL, changed INTEGER NOT NULL, removed INTEGER)");
        db.execSQL("CREATE INDEX expenses_day ON expenses(day)");
        db.execSQL("CREATE INDEX expenses_source ON expenses(source)");
        db.execSQL("CREATE VIEW spends AS SELECT id, day, substr(day, 1, 7) AS month, what, " + AMOUNT + " AS amount,"
            + " currency, category, ledger, " + PAYER + " AS paid_by, note, source FROM expenses WHERE removed IS NULL");
    }

    @Override
    public void onUpgrade(SQLiteDatabase db, int from, int to) {}

    /** One spend as stored. */
    static final class Spend {
        long id, minor;
        int digits;
        String day, what, currency, category, ledger, paidBy, note, source;

        String amount() { return SpendStore.amount(minor, digits); }

        String money() { return amount() + " " + currency; }

        String payer() { return paidBy.isEmpty() ? USER : paidBy; }
    }

    /** A sum in one currency; `name` is what it is the sum of (a category, a ledger), or "". */
    static final class Sum {
        String name = "", currency;
        long minor;
        int digits, count;

        String amount() { return SpendStore.amount(minor, digits) + " " + currency; }
    }

    /** As stored: the user, however they are called, is "". */
    static String payer(String name) {
        return Arrays.asList(USER, "the user", "me", "myself", "i").contains(name.toLowerCase(Locale.ROOT)) ? "" : name;
    }

    static String amount(long minor, int digits) { return BigDecimal.valueOf(minor, digits).toPlainString(); }

    // --- which spends --------------------------------------------------------------------------------------------

    /** Which spends: every field left null matches all. */
    static final class Filter {
        String from, to, category, ledger, paidBy, text;
        boolean removed;  // the ones taken out, instead of the ones that count

        String where(List<String> args) {
            StringBuilder w = new StringBuilder(removed ? "removed IS NOT NULL" : "removed IS NULL");
            if (from != null) { w.append(" AND day >= ?"); args.add(from); }
            if (to != null) { w.append(" AND day <= ?"); args.add(to); }
            if (category != null) { w.append(" AND category = ? COLLATE NOCASE"); args.add(category); }
            if (ledger != null) { w.append(" AND ledger = ? COLLATE NOCASE"); args.add(ledger); }
            if (paidBy != null) { w.append(" AND paid_by = ? COLLATE NOCASE"); args.add(paidBy); }
            if (text != null) for (String word : text.trim().split("\\s+")) {
                w.append(" AND instr(lower(what || ' ' || note || ' ' || source), ?) > 0");
                args.add(word.toLowerCase(Locale.ROOT));
            }
            return w.toString();
        }

        static Filter month(YearMonth m) {
            Filter f = new Filter();
            f.from = m.atDay(1).toString();
            f.to = m.atEndOfMonth().toString();
            return f;
        }
    }

    /** Newest first. */
    List<Spend> spends(Filter filter, int limit, int skip) {
        List<String> args = new ArrayList<>();
        String where = filter.where(args);
        return read("SELECT * FROM expenses WHERE " + where + " ORDER BY day DESC, id DESC LIMIT " + limit + " OFFSET " + skip, args);
    }

    /** The first and the last day of the matching spends; null twice when there are none. */
    String[] days(Filter filter) {
        List<String> args = new ArrayList<>();
        String where = filter.where(args);
        try (Cursor c = getReadableDatabase().rawQuery("SELECT MIN(day), MAX(day) FROM expenses WHERE " + where, args.toArray(new String[0]))) {
            c.moveToFirst();
            return new String[]{c.getString(0), c.getString(1)};
        }
    }

    Spend spend(long id, boolean removed) {
        List<Spend> found = read("SELECT * FROM expenses WHERE id = " + id + " AND removed IS " + (removed ? "NOT NULL" : "NULL"),
            new ArrayList<>());
        return found.isEmpty() ? null : found.get(0);
    }

    private List<Spend> read(String sql, List<String> args) {
        List<Spend> out = new ArrayList<>();
        try (Cursor c = getReadableDatabase().rawQuery(sql, args.toArray(new String[0]))) {
            while (c.moveToNext()) {
                Spend s = new Spend();
                s.id = c.getLong(c.getColumnIndexOrThrow("id"));
                s.minor = c.getLong(c.getColumnIndexOrThrow("minor"));
                s.digits = c.getInt(c.getColumnIndexOrThrow("digits"));
                s.day = c.getString(c.getColumnIndexOrThrow("day"));
                s.what = c.getString(c.getColumnIndexOrThrow("what"));
                s.currency = c.getString(c.getColumnIndexOrThrow("currency"));
                s.category = c.getString(c.getColumnIndexOrThrow("category"));
                s.ledger = c.getString(c.getColumnIndexOrThrow("ledger"));
                s.paidBy = c.getString(c.getColumnIndexOrThrow("paid_by"));
                s.note = c.getString(c.getColumnIndexOrThrow("note"));
                s.source = c.getString(c.getColumnIndexOrThrow("source"));
                out.add(s);
            }
        }
        return out;
    }

    /** The sums of the matching spends, per currency and `by` ("category", "ledger", "paid_by", "month", or null for
     *  one per currency): the largest first, the latest month first. */
    /** What these spends come to, a sum a currency. */
    static List<Sum> sums(List<Spend> spends) {
        Map<String, Sum> sums = new LinkedHashMap<>();
        for (Spend s : spends) {
            Sum sum = sums.get(s.currency);
            if (sum == null) sums.put(s.currency, sum = new Sum());
            sum.currency = s.currency;
            sum.digits = Math.max(sum.digits, s.digits);
            sum.minor += s.minor;
            sum.count++;
        }
        return new ArrayList<>(sums.values());
    }

    List<Sum> sums(Filter filter, String by) {
        List<String> args = new ArrayList<>();
        String where = filter.where(args), name;
        switch (by == null ? "" : by) {
            case "": name = "''"; break;
            case "ledger": name = "CASE ledger WHEN '' THEN 'no ledger' ELSE ledger END"; break;
            case "paid_by": name = PAYER; break;
            case "month": name = "substr(day, 1, 7)"; break;
            default: name = by;
        }
        List<Sum> out = new ArrayList<>();
        try (Cursor c = getReadableDatabase().rawQuery("SELECT " + name + ", currency, SUM(minor), MAX(digits), COUNT(*)"
                + " FROM expenses WHERE " + where + " GROUP BY 1, currency ORDER BY " + ("month".equals(by) ? "1 DESC, 3 DESC" : "3 DESC"), args.toArray(new String[0]))) {
            while (c.moveToNext()) {
                Sum s = new Sum();
                s.name = c.getString(0);
                s.currency = c.getString(1);
                s.minor = c.getLong(2);
                s.digits = c.getInt(3);
                s.count = c.getInt(4);
                out.add(s);
            }
        }
        return out;
    }

    /** The values in use in `column` ("category", "ledger", "paid_by" or "currency"), the latest used first. */
    List<String> used(String column) {
        List<String> out = new ArrayList<>();
        try (Cursor c = getReadableDatabase().rawQuery("SELECT " + column + " FROM expenses WHERE removed IS NULL AND "
                + column + " != '' GROUP BY " + column + " ORDER BY MAX(changed) DESC, MAX(id) DESC", null)) {
            while (c.moveToNext()) out.add(c.getString(0));
        }
        return out;
    }

    List<String> categories() {
        List<String> out = used("category");
        for (String each : CATEGORIES) if (match(out, each) == null) out.add(each);
        return out;
    }

    private static String match(List<String> values, String wanted) {
        for (String v : values) if (v.equalsIgnoreCase(wanted)) return v;
        return null;
    }

    // --- writing -------------------------------------------------------------------------------------------------

    /** The fields of `given` (named as in the action `add`) put on a spend, checked. `s` is new when its id is 0. */
    void fill(Spend s, JSONObject given) throws Refused {
        for (java.util.Iterator<String> i = given.keys(); i.hasNext();) {
            String key = i.next();
            if (!FIELDS.contains(key)) {
                throw new Refused("a spend has no field `" + key + "`. It has: " + String.join(", ", FIELDS));
            }
        }
        boolean fresh = s.id == 0;
        String before = fresh ? null : s.amount();
        if (fresh || given.has("what")) s.what = text(given, "what");
        if (s.what.isEmpty()) throw new Refused("a spend needs `what`: the shop or the thing");
        if (fresh || given.has("currency")) {
            s.currency = text(given, "currency").toUpperCase(Locale.ROOT);
            // Asked for by its code, Android makes up a currency for any three letters.
            Currency known = null;
            for (Currency c : Currency.getAvailableCurrencies()) if (c.getCurrencyCode().equals(s.currency)) known = c;
            if (known == null) throw new Refused("\"" + s.currency + "\" is not a currency: give its three-letter code, such as USD");
            s.digits = Math.max(0, known.getDefaultFractionDigits());
        }
        if (fresh || given.has("amount") || given.has("currency")) {
            String amount = given.has("amount") ? text(given, "amount") : before;
            if (amount == null || amount.isEmpty()) throw new Refused("\"" + s.what + "\" needs an amount");
            try {
                s.minor = new BigDecimal(amount).movePointRight(s.digits).longValueExact();
            } catch (NumberFormatException e) {
                throw new Refused("\"" + amount + "\" is not an amount: a plain number, such as 1249.50");
            } catch (ArithmeticException e) {
                throw new Refused(amount + " " + s.currency + " has more decimals than " + s.currency + " has, or is too large");
            }
        }
        if (fresh || given.has("day")) {
            String day = text(given, "day");
            try {
                s.day = (day.isEmpty() ? LocalDate.now() : LocalDate.parse(day)).toString();
            } catch (DateTimeParseException e) {
                throw new Refused("\"" + day + "\" is not a day: write it YYYY-MM-DD");
            }
        }
        // One spelling of a category and a ledger: the one in use.
        if (fresh || given.has("category")) {
            String category = text(given, "category");
            String known = match(categories(), category.isEmpty() ? "Other" : category);
            s.category = known == null ? category : known;
        }
        if (fresh || given.has("ledger")) {
            String ledger = text(given, "ledger"), known = match(used("ledger"), ledger);
            s.ledger = known == null ? ledger : known;
        }
        if (fresh || given.has("paid_by")) s.paidBy = payer(text(given, "paid_by"));
        if (fresh || given.has("note")) s.note = text(given, "note");
        if (fresh || given.has("source")) s.source = text(given, "source");
    }

    private static String text(JSONObject o, String key) {
        return o.isNull(key) ? "" : String.valueOf(o.opt(key)).trim();
    }

    /** Write a new spend (id 0) or a changed one; its id. */
    long save(SQLiteDatabase db, Spend s) {
        long now = System.currentTimeMillis();
        ContentValues v = new ContentValues();
        v.put("day", s.day);
        v.put("what", s.what);
        v.put("minor", s.minor);
        v.put("digits", s.digits);
        v.put("currency", s.currency);
        v.put("category", s.category);
        v.put("ledger", s.ledger);
        v.put("paid_by", s.paidBy);
        v.put("note", s.note);
        v.put("source", s.source);
        v.put("changed", now);
        if (s.id != 0) {
            db.update("expenses", v, "id = " + s.id, null);
        } else {
            v.put("added", now);
            s.id = db.insertOrThrow("expenses", null, v);
        }
        return s.id;
    }

    /** The id of the latest spend recorded, 0 when there is none. */
    long latest() {
        try (Cursor c = getReadableDatabase().rawQuery("SELECT IFNULL(MAX(id), 0) FROM expenses", null)) {
            c.moveToFirst();
            return c.getLong(0);
        }
    }

    /** The spend up to the id `last` that came from the same place, on the same day for the same money, or null. */
    Spend same(Spend s, long last) {
        if (s.source.isEmpty()) return null;
        List<Spend> found = read("SELECT * FROM expenses WHERE removed IS NULL AND source = ? COLLATE NOCASE AND day = ? AND currency = ?"
            + " AND minor = " + s.minor + " AND id <= " + last + " LIMIT 1", Arrays.asList(s.source, s.day, s.currency));
        return found.isEmpty() ? null : found.get(0);
    }

    /** The spend up to the id `last` with the same day, name and amount, or null. */
    Spend alike(Spend s, long last) {
        List<Spend> found = read("SELECT * FROM expenses WHERE removed IS NULL AND day = ? AND what = ? COLLATE NOCASE AND currency = ?"
            + " AND minor = " + s.minor + " AND id <= " + last + " LIMIT 1", Arrays.asList(s.day, s.what, s.currency));
        return found.isEmpty() ? null : found.get(0);
    }

    /** Take spends out, or put them back: all of them, or none when one is not there. */
    void remove(long[] ids, boolean back) throws Refused {
        SQLiteDatabase db = getWritableDatabase();
        db.beginTransaction();
        try {
            for (long id : ids) {
                ContentValues v = new ContentValues();
                if (back) v.putNull("removed"); else v.put("removed", System.currentTimeMillis());
                if (db.update("expenses", v, "id = " + id + " AND removed IS " + (back ? "NOT NULL" : "NULL"), null) == 0) {
                    throw new Refused("no " + (back ? "removed " : "") + "spend has the id " + id + "; nothing was changed");
                }
            }
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
        changed();
    }

    /** The screen, when it is open, shows what was written. */
    void changed() { context.getContentResolver().notifyChange(CHANGED, null); }

    // --- one SELECT of the agent's own ---------------------------------------------------------------------------

    /** Runs on a connection that cannot write, for a few seconds at most. Its rows as a table. */
    String query(String sql) throws Exception {
        sql = sql.trim();
        String start = sql.toLowerCase(Locale.ROOT);
        if (!start.startsWith("select") && !start.startsWith("with")) throw new Refused("`sql` must be one SELECT on the table spends");
        getReadableDatabase();  // made on its first use
        CancellationSignal stop = new CancellationSignal();
        HandlerThread clock = new HandlerThread("query-limit");
        clock.start();
        new Handler(clock.getLooper()).postDelayed(stop::cancel, QUERY_MS);
        try (SQLiteDatabase db = SQLiteDatabase.openDatabase(context.getDatabasePath("expenses.db").getPath(), null,
                 SQLiteDatabase.OPEN_READONLY);
             Cursor c = db.rawQuery(sql, null, stop)) {
            Table table = new Table(c.getColumnNames());
            while (table.size() < QUERY_ROWS && c.moveToNext()) {
                Object[] row = new Object[c.getColumnCount()];
                for (int i = 0; i < row.length; i++) {
                    // Sums of decimals: 0.30000000000000004 is 0.3.
                    row[i] = c.getType(i) != Cursor.FIELD_TYPE_FLOAT ? c.getString(i)
                        : BigDecimal.valueOf(c.getDouble(i)).setScale(4, RoundingMode.HALF_UP).stripTrailingZeros().toPlainString();
                }
                table.row(row);
            }
            int all = c.getCount();
            String of = " of " + sql.replaceAll("\\s+", " ");
            if (all == 0) return "No rows" + of;
            return (all == 1 ? "1 row" : all + " rows") + (all > table.size() ? " (the first " + table.size() + " shown)" : "") + of + "\n" + table;
        } catch (android.os.OperationCanceledException e) {
            throw new Refused("the query took longer than " + QUERY_MS / 1000 + " seconds");
        } catch (SQLiteException e) {
            throw new Refused("the query failed: " + e.getMessage()
                + ". The table is spends(id, day, month, what, amount, currency, category, ledger, paid_by, note, source)");
        } finally {
            clock.quit();
        }
    }
}
