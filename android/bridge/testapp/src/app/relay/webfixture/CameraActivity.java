package app.relay.webfixture;

import android.app.Activity;
import android.graphics.ImageFormat;
import android.graphics.Rect;
import android.graphics.YuvImage;
import android.hardware.Camera;
import android.os.Bundle;
import android.util.Log;
import android.view.SurfaceHolder;
import android.view.SurfaceView;

import java.io.File;
import java.io.FileOutputStream;

/**
 * A camera screen on the old API (android.hardware.Camera), as older scanner screens are built: a SurfaceView
 * preview, frames handed to a callback, a photo on a tap. Once a second the frame the callback got is saved as
 * frame.jpg in the app's external files folder, and a tap saves the photo as photo.jpg, for a test to read.
 */
@SuppressWarnings("deprecation")
public class CameraActivity extends Activity implements SurfaceHolder.Callback, Camera.PreviewCallback {
    private Camera camera;
    private long saved;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        SurfaceView view = new SurfaceView(this);
        view.getHolder().addCallback(this);
        view.setOnClickListener(v -> {
            if (camera != null) camera.takePicture(null, null, (data, c) -> { save("photo.jpg", data); c.startPreview(); });
        });
        setContentView(view);
    }

    @Override public void surfaceCreated(SurfaceHolder holder) {
        try {
            camera = Camera.open();
            camera.setDisplayOrientation(90);
            camera.setPreviewDisplay(holder);
            camera.setPreviewCallback(this);
            camera.startPreview();
        } catch (Exception e) {
            Log.e("fixture-camera", "could not start", e);
        }
    }

    @Override public void onPreviewFrame(byte[] data, Camera c) {
        long now = System.currentTimeMillis();
        if (now - saved < 1000) return;
        saved = now;
        Camera.Size size = c.getParameters().getPreviewSize();
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        new YuvImage(data, ImageFormat.NV21, size.width, size.height, null).compressToJpeg(new Rect(0, 0, size.width, size.height), 85, out);
        save("frame.jpg", out.toByteArray());
    }

    private void save(String name, byte[] data) {
        try (FileOutputStream file = new FileOutputStream(new File(getExternalFilesDir(null), name))) {
            file.write(data);
        } catch (Exception e) {
            Log.e("fixture-camera", "could not save " + name, e);
        }
    }

    @Override public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) { }

    @Override public void surfaceDestroyed(SurfaceHolder holder) {
        if (camera == null) return;
        camera.setPreviewCallback(null);
        camera.stopPreview();
        camera.release();
        camera = null;
    }
}
