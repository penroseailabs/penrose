package app.penrose.expenses;

import android.app.Activity;
import android.database.ContentObserver;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.time.LocalDate;
import java.time.YearMonth;
import java.time.format.DateTimeFormatter;
import java.util.List;
import java.util.Locale;

/**
 * The spends on one screen: the period's total, where it went, and each spend. A month at a time, or a whole ledger
 * when one is chosen. It shows what penrose records as it is recorded. A tap on a spend opens it to change or remove.
 */
public class SpendListActivity extends Activity {
    private static final int SHOWN = 1000;
    private static final DateTimeFormatter MONTH = DateTimeFormatter.ofPattern("LLLL yyyy", Locale.getDefault());
    private static final DateTimeFormatter DAY = DateTimeFormatter.ofPattern("EEE yyyy-MM-dd", Locale.getDefault());

    private SpendStore store;
    private YearMonth month = YearMonth.now();
    private String ledger;  // the chosen one, shown whole; null: a month of everything
    private LinearLayout page;
    private final ContentObserver changes = new ContentObserver(new Handler(Looper.getMainLooper())) {
        @Override public void onChange(boolean self) { draw(); }
    };

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        store = SpendStore.of(this);
        if (saved != null) {
            month = YearMonth.parse(saved.getString("month"));
            ledger = saved.getString("ledger");
        }
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setFitsSystemWindows(true);
        page = column();
        page.setPadding(dp(20), dp(16), dp(20), dp(32));
        scroll.addView(page);
        setContentView(scroll);
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putString("month", month.toString());
        out.putString("ledger", ledger);
    }

    @Override
    protected void onStart() {
        super.onStart();
        getContentResolver().registerContentObserver(SpendStore.CHANGED, false, changes);
        draw();
    }

    @Override
    protected void onStop() {
        super.onStop();
        getContentResolver().unregisterContentObserver(changes);
    }

    private void draw() {
        page.removeAllViews();
        List<String> ledgers = store.used("ledger");
        if (ledger != null && !ledgers.contains(ledger)) ledger = null;
        SpendStore.Filter filter;
        if (ledger == null) {
            filter = SpendStore.Filter.month(month);
        } else {
            filter = new SpendStore.Filter();
            filter.ledger = ledger;
        }

        page.addView(top());
        if (!ledgers.isEmpty()) page.addView(chips(ledgers));

        LinearLayout summary = card();
        List<SpendStore.Sum> totals = store.sums(filter, null);
        LinearLayout sums = column();
        sums.setId(R.id.total);
        if (totals.isEmpty()) sums.addView(words("Nothing spent", 26, R.color.soft, false));
        for (SpendStore.Sum s : totals) {
            // A sum and what it is of in one text: on the agent's screen, two texts are two things.
            sums.addView(words(s.amount() + (s.count == 1 ? " (1 spend)" : " (" + s.count + " spends)"), 24, R.color.ink, true));
        }
        summary.addView(sums);
        for (SpendStore.Sum total : totals) bars(summary, total, store.sums(filter, "category"));
        page.addView(summary);

        List<SpendStore.Spend> spends = store.spends(filter, SHOWN, 0);
        if (!spends.isEmpty()) {
            LinearLayout list = card();
            list.setId(R.id.spend_list);
            list.setPadding(dp(16), dp(6), dp(16), dp(6));
            String day = null;
            for (SpendStore.Spend s : spends) {
                if (!s.day.equals(day)) {
                    TextView heading = words(day(s.day), 13, R.color.soft, true);
                    heading.setPadding(0, dp(12), 0, dp(2));
                    list.addView(heading);
                    day = s.day;
                }
                list.addView(row(s));
            }
            page.addView(list);
        }
    }

    /** The period with its arrows, and Add. */
    private View top() {
        LinearLayout row = row();
        if (ledger == null) row.addView(button(R.id.previous_month, "‹", "Previous month", () -> { month = month.minusMonths(1); draw(); }));
        TextView period = words(ledger == null ? MONTH.format(month) : ledger, 20, R.color.ink, true);
        period.setId(R.id.period);
        period.setPadding(ledger == null ? dp(8) : 0, 0, dp(8), 0);
        period.setMaxLines(1);
        period.setEllipsize(TextUtils.TruncateAt.END);
        row.addView(period);
        if (ledger == null) row.addView(button(R.id.next_month, "›", "Next month", () -> { month = month.plusMonths(1); draw(); }));
        row.addView(new View(this), new LinearLayout.LayoutParams(0, 1, 1));
        TextView add = words("Add spend", 15, R.color.on_chosen, true);
        add.setId(R.id.add_spend);
        add.setPadding(dp(18), dp(9), dp(18), dp(9));
        add.setBackground(round(R.color.chosen, 22));
        add.setOnClickListener(v -> startActivity(SpendFormActivity.fresh(this, ledger)));
        row.addView(add);
        return row;
    }

    private View chips(List<String> ledgers) {
        LinearLayout row = row();
        row.setId(R.id.ledgers);
        row.addView(chip("By month", ledger == null, () -> { ledger = null; draw(); }));
        for (String each : ledgers) row.addView(chip(each, each.equals(ledger), () -> { ledger = each; draw(); }));
        HorizontalScrollView scroll = new HorizontalScrollView(this);
        scroll.setHorizontalScrollBarEnabled(false);
        scroll.addView(row);
        LinearLayout.LayoutParams at = wide();
        at.topMargin = dp(14);
        scroll.setLayoutParams(at);
        return scroll;
    }

    private View chip(String text, boolean chosen, Runnable tap) {
        TextView chip = words(text, 14, chosen ? R.color.on_chosen : R.color.ink, false);
        chip.setPadding(dp(14), dp(7), dp(14), dp(7));
        chip.setBackground(round(chosen ? R.color.chosen : R.color.card, 18));
        chip.setSelected(chosen);
        chip.setOnClickListener(v -> tap.run());
        LinearLayout.LayoutParams at = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        at.rightMargin = dp(8);
        chip.setLayoutParams(at);
        return chip;
    }

    /** Where one currency's total went: a category a line, each with its share of the largest. */
    private void bars(LinearLayout into, SpendStore.Sum total, List<SpendStore.Sum> parts) {
        long most = 0;
        for (SpendStore.Sum s : parts) if (s.currency.equals(total.currency)) most = Math.max(most, s.minor);
        for (SpendStore.Sum s : parts) {
            if (!s.currency.equals(total.currency)) continue;
            TextView line = words(s.name + ": " + s.amount() + " (" + s.count + ")", 14, R.color.ink, false);
            line.setPadding(0, dp(12), 0, dp(4));
            into.addView(line);
            float share = most <= 0 || s.minor <= 0 ? 0 : Math.max(0.01f, (float) s.minor / most);
            LinearLayout track = new LinearLayout(this);
            track.setBackground(round(R.color.line, 3));
            View bar = new View(this);
            bar.setBackground(round(R.color.bar, 3));
            track.addView(bar, new LinearLayout.LayoutParams(0, dp(5), share));
            track.addView(new View(this), new LinearLayout.LayoutParams(0, dp(5), 1 - share));
            into.addView(track, wide());
        }
    }

    private View row(SpendStore.Spend s) {
        LinearLayout row = row();
        row.setId(R.id.spend);
        row.setPadding(0, dp(9), 0, dp(9));
        LinearLayout left = column();
        TextView what = words(s.what, 16, R.color.ink, false);
        left.addView(what);
        StringBuilder about = new StringBuilder("#" + s.id + " · " + s.category);  // the id the actions know it by
        if (ledger == null && !s.ledger.isEmpty()) about.append(" · ").append(s.ledger);
        if (!s.paidBy.isEmpty()) about.append(" · paid by ").append(s.paidBy);
        if (!s.note.isEmpty()) about.append(" · ").append(s.note);
        left.addView(words(about.toString(), 13, R.color.soft, false));
        row.addView(left, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        TextView amount = words(s.amount() + " " + s.currency, 16, R.color.ink, false);
        amount.setPadding(dp(12), 0, 0, 0);
        row.addView(amount);
        row.setOnClickListener(v -> startActivity(SpendFormActivity.of(this, s.id)));
        return row;
    }

    private static String day(String iso) {
        LocalDate day = LocalDate.parse(iso), today = LocalDate.now();
        return (day.equals(today) ? "Today, " : day.equals(today.minusDays(1)) ? "Yesterday, " : "") + DAY.format(day);
    }

    // --- views ---------------------------------------------------------------------------------------------------

    private TextView button(int id, String sign, String says, Runnable tap) {
        TextView b = words(sign, 26, R.color.ink, false);
        b.setId(id);
        b.setGravity(Gravity.CENTER);
        b.setContentDescription(says);
        b.setMinWidth(dp(40));
        b.setMinHeight(dp(40));
        b.setOnClickListener(v -> tap.run());
        return b;
    }

    private TextView words(String text, int size, int color, boolean strong) {
        TextView t = new TextView(this);
        t.setText(text);
        t.setTextSize(size);
        t.setTextColor(getColor(color));
        if (strong) t.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        return t;
    }

    private LinearLayout card() {
        LinearLayout card = column();
        card.setPadding(dp(16), dp(16), dp(16), dp(18));
        card.setBackground(round(R.color.card, 18));
        LinearLayout.LayoutParams at = wide();
        at.topMargin = dp(16);
        card.setLayoutParams(at);
        return card;
    }

    private LinearLayout column() {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        return l;
    }

    private LinearLayout row() {
        LinearLayout l = new LinearLayout(this);
        l.setGravity(Gravity.CENTER_VERTICAL);
        return l;
    }

    private static LinearLayout.LayoutParams wide() {
        return new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
    }

    private GradientDrawable round(int color, int radius) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(getColor(color));
        d.setCornerRadius(dp(radius));
        return d;
    }

    private int dp(float v) { return Math.round(v * getResources().getDisplayMetrics().density); }
}
