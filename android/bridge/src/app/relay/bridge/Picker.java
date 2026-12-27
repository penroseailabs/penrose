package app.relay.bridge;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipDescription;
import android.content.Intent;
import android.net.Uri;
import android.provider.DocumentsContract;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * Answers Android's own file or photo picker with files named by the host, as a tap on them would: the picker returns
 * them to the app or page that opened it, with the right to read them, and closes. The bridge runs inside both pickers,
 * so the answer is theirs. An app's own gallery (WhatsApp's) is a screen of that app and is never answered here.
 */
final class Picker {
    private static final String STORAGE = "com.android.externalstorage.documents";
    private static final List<String> ASKS = Arrays.asList(
        Intent.ACTION_GET_CONTENT, Intent.ACTION_OPEN_DOCUMENT, "android.provider.action.PICK_IMAGES");

    private Picker() {}

    /** `files`: [{"name", "path" below the shared storage, "id" in the media index, "type"}]. On the main thread. */
    static JSONObject attach(JSONArray files) throws Exception {
        Activity picker = Dump.currentActivity();
        Intent asked = picker == null ? null : picker.getIntent();
        Intent behind = asked == null || !Module.pkg.contains("intentresolver") ? null : (Intent) asked.getParcelableExtra(Intent.EXTRA_INTENT);
        if (behind != null && ASKS.contains(behind.getAction())) return files(picker, behind);
        if (asked == null || !ASKS.contains(asked.getAction()) || !system(Module.pkg)) {
            return new JSONObject().put("ok", false).put("not_picker", true).put("error", "no file picker is open");
        }
        if (files.length() > 1 && !several(asked)) {
            return refuse("it takes one file at a time");
        }
        String[] wanted = wanted(asked);
        ArrayList<Uri> found = new ArrayList<>();
        for (int i = 0; i < files.length(); i++) {
            JSONObject file = files.getJSONObject(i);
            String type = file.getString("type");
            if (!fits(type, wanted)) {
                return refuse("it takes " + String.join(", ", wanted) + ", and " + file.getString("name") + " is " + type);
            }
            found.add(Module.pkg.contains("documentsui")
                ? DocumentsContract.buildDocumentUri(STORAGE, "primary:" + file.getString("path"))
                : Uri.parse("content://media/external/" + (type.startsWith("video/") ? "video" : "images") + "/media/" + file.getLong("id")));
        }
        int flags = Intent.FLAG_GRANT_READ_URI_PERMISSION;
        if (Intent.ACTION_OPEN_DOCUMENT.equals(asked.getAction())) {
            flags |= Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION;
        }
        Intent answer = new Intent().addFlags(flags);
        if (found.size() == 1) answer.setData(found.get(0));
        if (several(asked)) {
            ClipData clip = new ClipData(new ClipDescription(null, wanted), new ClipData.Item(found.get(0)));
            for (int i = 1; i < found.size(); i++) clip.addItem(new ClipData.Item(found.get(i)));
            answer.setClipData(clip);
        }
        picker.setResult(Activity.RESULT_OK, answer);
        picker.finish();
        return new JSONObject().put("ok", true).put("count", found.size());
    }

    /** Android's "Camera or Files?" sheet, before the picker: goes on to Files, as a tap on it does, and the picker's
     * answer goes back to whoever opened the sheet. The host then asks the picker. */
    private static JSONObject files(Activity sheet, Intent behind) throws Exception {
        Intent any = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*");
        android.content.pm.ResolveInfo picker = sheet.getPackageManager().resolveActivity(any, 0);  // only the system's own takes it
        if (picker == null) return refuse("there is no Files app to go on to");
        sheet.startActivity(new Intent(behind).setPackage(picker.activityInfo.packageName).addFlags(Intent.FLAG_ACTIVITY_FORWARD_RESULT));
        sheet.finish();
        return new JSONObject().put("ok", true).put("opening", picker.activityInfo.packageName);
    }

    private static boolean system(String pkg) {
        return pkg.contains("documentsui") || pkg.contains("providers.media") || pkg.contains("photopicker");
    }

    private static boolean several(Intent asked) {
        return asked.getBooleanExtra(Intent.EXTRA_ALLOW_MULTIPLE, false)
            || asked.getIntExtra("android.provider.extra.PICK_IMAGES_MAX", 1) > 1;
    }

    private static String[] wanted(Intent asked) {
        String[] types = asked.getStringArrayExtra(Intent.EXTRA_MIME_TYPES);
        if (types != null && types.length > 0) return types;
        if (asked.getType() != null) return new String[] {asked.getType()};
        return ASKS.indexOf(asked.getAction()) == 2 ? new String[] {"image/*", "video/*"} : new String[] {"*/*"};
    }

    private static boolean fits(String type, String[] wanted) {
        for (String want : wanted) if (ClipDescription.compareMimeTypes(type, want)) return true;
        return false;
    }

    private static JSONObject refuse(String why) throws Exception {
        return new JSONObject().put("ok", false).put("error", why);
    }
}
