package app.penrose.web;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.Messenger;
import android.os.Parcel;
import android.os.ParcelFileDescriptor;
import android.os.RemoteException;
import android.os.SystemClock;

import java.net.URI;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executor;
import java.util.concurrent.TimeUnit;

/**
 * The phone's Chrome, reached without showing it.
 *
 * Chrome's debug connection takes only root, adb and Chrome itself. relay-bridge runs inside Chrome: asked by an app that
 * holds penrose's signature permission, it opens a connection there and hands it over (bridge DebugSocket.java).
 *
 * This app stays bound to the service Chrome offers for Custom Tabs. That starts Chrome with nothing on screen, and while
 * this app is in use Android neither freezes nor ends Chrome, as it does with a Chrome in the background that is
 * talked to all the same.
 */
final class Chrome {
    private Chrome() {}

    static final String PACKAGE = "com.android.chrome";
    private static final String SERVICE = "android.support.customtabs.ICustomTabsService";
    private static final int WARMUP = IBinder.FIRST_CALL_TRANSACTION + 1;
    private static final String ASK = "app.penrose.bridge.DEBUG_SOCKET";
    private static final long READY_MS = 12_000;

    private static HandlerThread thread;
    private static ServiceConnection bound;
    private static volatile IBinder service;

    static synchronized Cdp connect(Context context) throws Cdp.Failed {
        if (thread == null) {
            thread = new HandlerThread("answers");
            thread.start();
        }
        start(context);
        String why = "it did not answer";
        for (long until = SystemClock.elapsedRealtime() + READY_MS; SystemClock.elapsedRealtime() < until;) {
            try {
                String url = Cdp.version(ask(context)).getString("webSocketDebuggerUrl");
                return new Cdp(ask(context), URI.create(url).getPath());
            } catch (Exception e) {
                why = e.getMessage();
                SystemClock.sleep(200);
            }
        }
        throw new Cdp.Failed("Chrome cannot be reached on this phone: " + why, true);
    }

    private static void start(Context context) throws Cdp.Failed {
        if (service != null && service.isBinderAlive()) return;
        if (bound != null) context.unbindService(bound);
        CountDownLatch there = new CountDownLatch(1);
        bound = new ServiceConnection() {
            @Override public void onServiceConnected(ComponentName name, IBinder binder) { service = binder; there.countDown(); }
            @Override public void onServiceDisconnected(ComponentName name) { service = null; }
        };
        Executor now = Runnable::run;
        Intent to = new Intent("android.support.customtabs.action.CustomTabsService").setPackage(PACKAGE);
        try {
            if (!context.bindService(to, Context.BIND_AUTO_CREATE, now, bound) || !there.await(8, TimeUnit.SECONDS)) {
                throw new Cdp.Failed("Chrome did not start on this phone", true);
            }
            Parcel in = Parcel.obtain(), out = Parcel.obtain();
            try {
                in.writeInterfaceToken(SERVICE);
                in.writeLong(0);
                service.transact(WARMUP, in, out, 0);  // starts its browser, where a Chrome that only runs has none
                out.readException();
            } finally {
                in.recycle();
                out.recycle();
            }
        } catch (InterruptedException | RemoteException e) {
            throw new Cdp.Failed("Chrome did not start on this phone", true);
        }
    }

    /** A new debug connection, from the bridge inside Chrome. */
    private static ParcelFileDescriptor ask(Context context) throws Exception {
        ArrayBlockingQueue<Bundle> answer = new ArrayBlockingQueue<>(1);
        Messenger to = new Messenger(new Handler(thread.getLooper(), m -> answer.offer(m.getData())));
        context.sendBroadcast(new Intent(ASK).setPackage(PACKAGE).addFlags(Intent.FLAG_RECEIVER_FOREGROUND).putExtra("to", to));
        Bundle got = answer.poll(3, TimeUnit.SECONDS);
        if (got == null) throw new Exception("penrose's bridge does not run in Chrome, or is too old");
        ParcelFileDescriptor fd = got.getParcelable("socket");
        if (fd == null) throw new Exception(got.getString("error", "no connection"));
        return fd;
    }
}
