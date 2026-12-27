package app.relay.bridge;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.net.LocalSocket;
import android.net.LocalSocketAddress;
import android.os.Bundle;
import android.os.Message;
import android.os.Messenger;
import android.os.ParcelFileDescriptor;

/**
 * Chrome's debug connection, for penrose's own apps on the phone (android/apps/web). Chrome's socket takes only root, adb
 * and Chrome's own user, so it is opened here, inside Chrome, and the open connection is handed over: nothing passes
 * through this process afterwards.
 *
 * Who asks must hold app.penrose.permission.USE_APP_TOOLS, which Android gives only to apps signed with penrose's key: a
 * connection reads and does everything the user can in Chrome.
 */
final class DebugSocket {
    private DebugSocket() {}

    static final String ASK = "app.penrose.bridge.DEBUG_SOCKET";
    private static final String PERMISSION = "app.penrose.permission.USE_APP_TOOLS";
    private static final String SOCKET = "chrome_devtools_remote";

    static void offer(Context app) {
        app.registerReceiver(new BroadcastReceiver() {
            @Override public void onReceive(Context context, Intent intent) {
                Messenger to = intent.getParcelableExtra("to");
                if (to != null) new Thread(() -> answer(to), "relay-debug-socket").start();
            }
        }, new IntentFilter(ASK), PERMISSION, null, Context.RECEIVER_EXPORTED);
    }

    private static void answer(Messenger to) {
        Bundle data = new Bundle();
        try (LocalSocket socket = new LocalSocket()) {
            try {
                socket.connect(new LocalSocketAddress(SOCKET));
                data.putParcelable("socket", ParcelFileDescriptor.dup(socket.getFileDescriptor()));
            } catch (Exception e) {
                data.putString("error", "Chrome's browser is not up yet");
            }
            Message m = Message.obtain();
            m.setData(data);
            to.send(m);
            ParcelFileDescriptor given = data.getParcelable("socket");
            if (given != null) given.close();
        } catch (Exception e) {
            Problems.record("debug_socket", "the connection could not be handed over", e);
        }
    }
}
