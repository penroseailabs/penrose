package app.penrose.expenses;

import android.app.Activity;
import android.app.DatePickerDialog;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.text.InputType;
import android.view.View;
import android.view.ViewGroup;
import android.widget.ArrayAdapter;
import android.widget.AutoCompleteTextView;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import app.penrose.kit.AppTools.Refused;

import org.json.JSONException;
import org.json.JSONObject;

import java.time.LocalDate;
import java.util.Currency;
import java.util.List;
import java.util.Locale;

/** One spend, new or recorded, to fill in by hand. What it refuses, it refuses as the action `add` does
 *  (SpendStore.fill), and says so on the form. */
public final class SpendFormActivity extends Activity {
    private static final String ID = "spend_id", LEDGER = "ledger";

    private SpendStore store;
    private SpendStore.Spend spend;  // null: a new one
    private LinearLayout form;
    private EditText what, amount, currency, day, category, ledger, paidBy, note;
    private TextView problem;

    /** The form for a new spend in `ledger` (null: none). */
    static Intent fresh(Context context, String ledger) {
        return new Intent(context, SpendFormActivity.class).putExtra(LEDGER, ledger);
    }

    /** The form for a recorded spend. */
    static Intent of(Context context, long id) {
        return new Intent(context, SpendFormActivity.class).putExtra(ID, id);
    }

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        store = SpendStore.of(this);
        long id = getIntent().getLongExtra(ID, 0);
        spend = id == 0 ? null : store.spend(id, false);
        if (id != 0 && spend == null) {  // removed meanwhile
            finish();
            return;
        }
        boolean fresh = spend == null;
        String title = fresh ? "New spend" : "Spend #" + id;
        setTitle(title);
        form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(dp(20), dp(16), dp(20), dp(32));
        TextView heading = label(title);
        heading.setTextSize(20);
        heading.setTextColor(getColor(R.color.ink));
        form.addView(heading);

        String in = getIntent().getStringExtra(LEDGER);
        int sentence = InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES;
        what = field(R.id.what, "What", fresh ? "" : spend.what, sentence, null);
        amount = field(R.id.amount, "Amount", fresh ? "" : spend.amount(),
            InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_DECIMAL | InputType.TYPE_NUMBER_FLAG_SIGNED, null);
        List<String> currencies = store.used("currency");
        currency = field(R.id.currency, "Currency", fresh ? (currencies.isEmpty() ? local() : currencies.get(0)) : spend.currency,
            InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS, currencies);
        // Typed or picked: YYYY-MM-DD, as the actions take it.
        day = field(R.id.day, "Day (YYYY-MM-DD)", fresh ? LocalDate.now().toString() : spend.day,
            InputType.TYPE_CLASS_DATETIME | InputType.TYPE_DATETIME_VARIATION_DATE, null);
        form.addView(button(R.id.pick_day, "Pick the day", this::pickDay));
        category = field(R.id.category, "Category", fresh ? "" : spend.category, sentence, store.categories());
        ledger = field(R.id.ledger, "Ledger (a trip, a project), if any", fresh ? (in == null ? "" : in) : spend.ledger,
            sentence, store.used("ledger"));
        paidBy = field(R.id.paid_by, "Paid by, if not you", fresh ? "" : spend.paidBy,
            InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_WORDS, store.used("paid_by"));
        note = field(R.id.note, "Note", fresh ? "" : spend.note, sentence, null);
        if (!fresh && !spend.source.isEmpty()) {
            TextView source = label("From: " + spend.source);
            source.setId(R.id.source);
            form.addView(source);
        }
        problem = label("");
        problem.setId(R.id.problem);
        problem.setTextColor(getColor(R.color.ink));
        problem.setVisibility(View.GONE);
        form.addView(problem);

        LinearLayout buttons = new LinearLayout(this);
        buttons.setPadding(0, dp(16), 0, 0);
        buttons.addView(button(R.id.save_spend, "Save", this::save));
        buttons.addView(button(R.id.cancel, "Cancel", this::finish));
        if (!fresh) buttons.addView(button(R.id.remove_spend, "Remove", this::remove));
        form.addView(buttons);

        ScrollView scroll = new ScrollView(this);
        scroll.setFitsSystemWindows(true);
        scroll.addView(form);
        setContentView(scroll);
    }

    private void save() {
        SpendStore.Spend s = spend == null ? new SpendStore.Spend() : store.spend(spend.id, false);
        try {
            if (s == null) throw new Refused("this spend was removed meanwhile");
            store.fill(s, new JSONObject().put("what", in(what)).put("amount", in(amount)).put("currency", in(currency))
                .put("day", in(day)).put("category", in(category)).put("ledger", in(ledger)).put("paid_by", in(paidBy))
                .put("note", in(note)));
        } catch (Refused | JSONException e) {
            refuse(e.getMessage());
            return;
        }
        store.save(store.getWritableDatabase(), s);
        store.changed();
        finish();
    }

    private void remove() {
        try {
            store.remove(new long[]{spend.id}, false);
            finish();
        } catch (Refused e) {
            refuse(e.getMessage());
        }
    }

    private void refuse(String why) {
        problem.setText("Not saved: " + why);
        problem.setVisibility(View.VISIBLE);
    }

    private void pickDay() {
        LocalDate at;
        try {
            at = LocalDate.parse(in(day));
        } catch (java.time.DateTimeException e) {
            at = LocalDate.now();
        }
        new DatePickerDialog(this, (p, y, m, d) -> day.setText(LocalDate.of(y, m + 1, d).toString()),
            at.getYear(), at.getMonthValue() - 1, at.getDayOfMonth()).show();
    }

    // --- views ---------------------------------------------------------------------------------------------------

    private EditText field(int id, String name, String value, int type, List<String> known) {
        TextView label = label(name);
        label.setLabelFor(id);
        form.addView(label);
        EditText e;
        if (known == null) {
            e = new EditText(this);
        } else {
            AutoCompleteTextView a = new AutoCompleteTextView(this);
            a.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_dropdown_item_1line, known));
            a.setThreshold(1);
            e = a;
        }
        e.setId(id);
        e.setInputType(type);
        e.setText(value);
        e.setHint(name);  // an empty field still says which it is
        e.setHintTextColor(getColor(R.color.line));
        e.setTextColor(getColor(R.color.ink));
        form.addView(e, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        return e;
    }

    private TextView label(String text) {
        TextView t = new TextView(this);
        t.setText(text);
        t.setTextSize(13);
        t.setTextColor(getColor(R.color.soft));
        t.setPadding(dp(4), dp(10), 0, 0);
        return t;
    }

    private Button button(int id, String text, Runnable tap) {
        Button b = new Button(this);
        b.setId(id);
        b.setText(text);
        b.setAllCaps(false);
        b.setOnClickListener(v -> tap.run());
        b.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        return b;
    }

    private static String in(EditText e) { return e.getText().toString().trim(); }

    private static String local() {
        try {
            Currency c = Currency.getInstance(Locale.getDefault());
            return c == null ? "" : c.getCurrencyCode();
        } catch (IllegalArgumentException e) {
            return "";
        }
    }

    private int dp(float v) { return Math.round(v * getResources().getDisplayMetrics().density); }
}
