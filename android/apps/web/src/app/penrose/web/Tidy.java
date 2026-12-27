package app.penrose.web;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.SystemClock;

/** Closes the pages when nobody has used one for ten minutes: each is a page's worth of memory in Chrome. */
public final class Tidy extends BroadcastReceiver {
    static final int MINUTES = 10;

    static void later(Context context) {
        PendingIntent run = PendingIntent.getBroadcast(context, 0, new Intent(context, Tidy.class), PendingIntent.FLAG_IMMUTABLE);
        context.getSystemService(AlarmManager.class).set(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + MINUTES * 60_000L, run);
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        PendingResult done = goAsync();
        new Thread(() -> {
            WebActions.closeAll();
            done.finish();
        }).start();
    }
}
