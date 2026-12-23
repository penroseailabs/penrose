package app.penrose.kit;

import android.app.Activity;
import android.graphics.Typeface;
import android.os.Bundle;
import android.text.InputType;
import android.util.TypedValue;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.time.LocalTime;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The one screen of every app of penrose's: its methods as text, for an agent that has the phone and nothing else.
 * A method is a line that says what it does and takes, and a field whose hint is the JSON to send. Type it, press
 * enter, and the answer is at the top. It is the same call, with the same answer, as penrose makes with no screen
 * (AppTools), and it is all made from assets/app.json: an app has no screen code of its own.
 *
 * It is laid out for how penrose reads a screen, not for a thumb. Everything is on one screen, in letters as small as
 * that takes, since what has to be scrolled to costs a turn and what is off the screen is not read. A line is cut at
 * 200 characters and a hint at 300 (android/bridge Dump, backend bridge/screen.py), so a longer line goes on in the next.
 */
public final class MethodScreen extends Activity {
    private static final int LINE = 190, PART = 9_000;  // characters; penrose reads 14,000 of a screen, methods and all
    private static final float LARGEST = 14, SMALLEST = 2;  // dp

    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private Methods methods;
    private LinearLayout page, answer;
    private List<String> parts = new ArrayList<>();
    private int part, asked;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        requestWindowFeature(android.view.Window.FEATURE_NO_TITLE);
        methods = Methods.of(this);
        page = column();
        page.setPadding(px(8), px(4), px(8), px(4));
        lines(page, "THIS APP: " + methods.app + ". " + methods.about);
        lines(page, "THIS SCREEN is all of it, made for agents: nothing to open, scroll or go back to. To do something, find its method"
            + " below, then type JSON like its hint into its field and submit it, both in one turn. The answer replaces this one:");
        answer = column();
        page.addView(answer);
        lines(page, "METHODS:");
        for (Methods.Method m : methods.all) {
            lines(page, m.name + ": " + m.does + " " + m.takes);
            page.addView(field(m));
        }
        // Whatever the answer's length, all of it is on the screen.
        page.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> { if (b - t != ob - ot || r - l != or - ol) fit(); });
        setContentView(page);
    }

    /** Fresh each time it comes to the front: it may have changed since, by a call without the screen. */
    @Override
    protected void onStart() {
        super.onStart();
        if (methods.find(methods.opensWith) != null) run(methods.opensWith, "{}", null);
        else show("ANSWER: none yet, no method was used");
    }

    @Override
    protected void onDestroy() {
        worker.shutdown();
        super.onDestroy();
    }

    private EditText field(Methods.Method m) {
        EditText field = new EditText(this);
        field.setContentDescription(m.name);
        field.setHint(m.example);
        field.setTypeface(Typeface.MONOSPACE);
        field.setSingleLine(true);
        field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        field.setImeOptions(EditorInfo.IME_ACTION_GO | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        field.setMinHeight(0);
        field.setMinimumHeight(0);
        field.setPadding(px(4), px(2), px(4), px(2));
        field.setOnEditorActionListener((v, action, event) -> {
            if (event == null || event.getAction() == android.view.KeyEvent.ACTION_DOWN) run(m.name, field.getText().toString(), field);
            return true;
        });
        return field;
    }

    /** The call penrose makes without the screen, made here: through the app's own provider. One typed runs away from
     *  this thread. The one on opening does not, so the first look at the app already has its answer. */
    private void run(String method, String typed, EditText field) {
        int mine = ++asked;
        String args = typed.trim().isEmpty() ? "{}" : typed;
        if (field != null) {
            getSystemService(InputMethodManager.class).hideSoftInputFromWindow(field.getWindowToken(), 0);
            show("RUNNING " + method + " ...");
        }
        Runnable call = () -> {
            String text;
            boolean ok = false;
            try {
                Bundle extras = new Bundle();
                extras.putString(AppTools.ARGS, args);
                JSONObject got = new JSONObject(getContentResolver().call(getPackageName() + ".tools", AppTools.ACTION, method, extras)
                    .getString(AppTools.ANSWER));
                ok = got.getBoolean("ok");
                text = ok ? got.getString("text") : got.getString("error");
            } catch (Exception e) {
                text = e.toString();
            }
            String head = (ok ? "ANSWER of " : "NOT DONE: ") + method + (field == null ? " {}, run on opening" : "")
                + ", at " + LocalTime.now().truncatedTo(ChronoUnit.SECONDS) + ":\n";
            String all = head + text;
            boolean done = ok;
            runOnUiThread(() -> {
                if (mine != asked) return;  // another was sent since
                if (done && field != null) field.setText("");  // one refused stays, to be put right
                show(all);
            });
        };
        if (field == null) call.run();
        else worker.execute(call);
    }

    // --- the answer, on one screen -------------------------------------------------------------------------------

    private void show(String text) {
        parts = split(text);
        part = 0;
        render();
    }

    private void render() {
        answer.removeAllViews();
        lines(answer, parts.get(part));
        if (parts.size() > 1) {
            Button next = new Button(this);
            next.setText("Part " + (part + 1) + " of " + parts.size() + " of this answer. Next part");
            next.setAllCaps(false);
            next.setMinHeight(0);
            next.setMinimumHeight(0);
            next.setPadding(px(4), px(2), px(4), px(2));
            next.setOnClickListener(v -> { part = (part + 1) % parts.size(); render(); });
            answer.addView(next);
        }
        fit();
    }

    /** At most PART characters each, cut between lines. */
    private static List<String> split(String text) {
        List<String> out = new ArrayList<>();
        StringBuilder b = new StringBuilder();
        for (String line : text.split("\n")) {
            if (b.length() > 0 && b.length() + line.length() > PART) {
                out.add(b.toString());
                b.setLength(0);
            }
            b.append(b.length() == 0 ? "" : "\n").append(line);
        }
        out.add(b.toString());
        return out;
    }

    /** The largest letters with which everything fits. */
    private void fit() {
        int width = page.getWidth(), height = page.getHeight();
        if (width == 0 || height == 0) return;
        float low = SMALLEST, high = LARGEST;
        for (int i = 0; i < 7; i++) {
            float size = i == 0 ? high : (low + high) / 2;
            size(page, size);
            page.measure(View.MeasureSpec.makeMeasureSpec(width, View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(0, View.MeasureSpec.UNSPECIFIED));
            if (page.getMeasuredHeight() <= height) {
                low = size;
                if (i == 0) break;
            } else {
                high = size;
            }
        }
        size(page, low);
        page.post(page::requestLayout);  // asked for while a layout runs, it would be dropped
    }

    private static void size(LinearLayout in, float dp) {
        for (int i = 0; i < in.getChildCount(); i++) {
            View v = in.getChildAt(i);
            if (v instanceof LinearLayout) size((LinearLayout) v, dp);
            else ((TextView) v).setTextSize(TypedValue.COMPLEX_UNIT_DIP, dp);
        }
    }

    /** A view a line, a long one going on in the next. */
    private void lines(LinearLayout in, String text) {
        for (String line : text.split("\n")) {
            String rest = line;
            while (!rest.isEmpty()) {
                int end = rest.length();
                if (end > LINE) {
                    end = rest.lastIndexOf(' ', LINE);
                    if (end < LINE / 2) end = LINE;
                }
                TextView v = new TextView(this);
                v.setText(rest.substring(0, end));
                v.setTextIsSelectable(false);
                in.addView(v);
                rest = rest.substring(end).trim();
            }
        }
    }

    private LinearLayout column() {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        return c;
    }

    private int px(int dp) { return Math.round(dp * getResources().getDisplayMetrics().density); }
}
