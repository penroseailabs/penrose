package app.relay.bridge;

import android.content.ClipData;
import android.content.ClipDescription;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.IBinder;

import java.lang.reflect.Method;
import java.util.ArrayList;

/**
 * Hands files to an app the way Android's share sheet does (ACTION_SEND), so that the app takes each for what it is:
 * a messenger sends a photo as a photo, where its own "Document" button sends the same file as a file.
 *
 * Run through app_process as the shell user, with this APK as the class path (backend/app/bridge/ops.py op_share).
 * `am start` cannot do it: it carries one stream at most, and it does not pass on the right to read a file, so an app
 * without access to the phone's storage gets nothing.
 *
 *   Share <package> <type> <text or ""> <content uri> [<content uri>...]
 *
 * Prints "opened <package/activity>", or "none" when the app takes no such files, or "failed <why>".
 */
public final class Share {
    private static final int GRANT = Intent.FLAG_GRANT_READ_URI_PERMISSION;

    public static void main(String[] args) {
        try {
            System.out.println(start(intent(args), args[1]));
        } catch (Throwable t) {
            Throwable cause = t.getCause() != null ? t.getCause() : t;
            System.out.println("failed " + cause.getClass().getSimpleName() + ": " + cause.getMessage());
        }
        System.exit(0);
    }

    private static Intent intent(String[] args) {
        ArrayList<Uri> files = new ArrayList<>();
        for (int i = 3; i < args.length; i++) files.add(Uri.parse(args[i]));
        Intent intent = new Intent(files.size() > 1 ? Intent.ACTION_SEND_MULTIPLE : Intent.ACTION_SEND)
            .setPackage(args[0]).setType(args[1]).addFlags(GRANT | Intent.FLAG_ACTIVITY_NEW_TASK);
        if (files.size() > 1) intent.putParcelableArrayListExtra(Intent.EXTRA_STREAM, files);
        else intent.putExtra(Intent.EXTRA_STREAM, files.get(0));
        if (!args[2].isEmpty()) intent.putExtra(Intent.EXTRA_TEXT, args[2]);
        // The right to read goes with the clip, never with an extra.
        ClipData clip = new ClipData(new ClipDescription(null, new String[] {args[1]}), new ClipData.Item(files.get(0)));
        for (int i = 1; i < files.size(); i++) clip.addItem(new ClipData.Item(files.get(i)));
        intent.setClipData(clip);
        return intent;
    }

    /** What `am start -W` does: returns once the app has drawn the screen it opened. */
    private static String start(Intent intent, String type) throws Exception {
        Object tasks = Class.forName("android.app.ActivityTaskManager").getMethod("getService").invoke(null);
        for (Method m : Class.forName("android.app.IActivityTaskManager").getMethods()) {
            // (caller, package, feature, intent, type, resultTo, resultWho, request, flags, profiler, options, user)
            if (!m.getName().equals("startActivityAndWait") || m.getParameterTypes().length != 12) continue;
            Object result = m.invoke(tasks, null, "com.android.shell", null, intent, type, (IBinder) null, null, 0, 0, null,
                (Bundle) null, 0);
            int code = result.getClass().getField("result").getInt(result);
            Object who = result.getClass().getField("who").get(result);
            if (code == -91 || code == -92) return "none";  // START_INTENT_NOT_RESOLVED, START_CLASS_NOT_FOUND
            if (code < 0) return "failed Android refused to start it (" + code + ")";
            return "opened " + (who == null ? intent.getPackage() + "/" : ((android.content.ComponentName) who).flattenToShortString());
        }
        return "failed this Android starts activities another way";
    }
}
