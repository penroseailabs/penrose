package app.relay.bridge;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ImageFormat;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.SurfaceTexture;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraDevice;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.CaptureRequest;
import android.hardware.camera2.params.OutputConfiguration;
import android.media.Image;
import android.media.ImageWriter;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import android.util.Log;
import android.util.Size;
import android.util.SparseArray;
import android.view.Surface;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.lang.ref.WeakReference;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.WeakHashMap;
import java.util.concurrent.atomic.AtomicInteger;

import de.robv.android.xposed.XC_MethodHook;

/**
 * What an app sees through the phone's camera is the picture penrose was given, not the emulator's test scene.
 *
 * The app's camera session is configured with one surface of ours in place of its own, so the real camera keeps
 * running (its capture results and their timing reach the app untouched) while its pictures go nowhere. For every
 * frame the camera reports as started, the surfaces that frame's request named get our picture instead, with that
 * frame's timestamp: drawn onto a preview, written as YUV into an analyser's reader, or as a JPEG into a photo
 * reader.
 *
 * The old camera API (android.hardware.Camera) works the same way with its own parts: its preview goes to a surface
 * of ours while the app's is drawn on, and the frames and photos its callbacks hand the app are ours. An app that
 * reaches the camera through the NDK is not covered.
 */
final class CameraFeed {
    private static final String TAG = "relay-camera";
    /** Where the picture comes from: a file the gateway writes (backend/app/gateway/camera.py), which any app may
     * read. It is looked at again for every frame, so a new picture, or a live view's next one, shows at once. */
    static final File PICTURE = new File("/data/local/tmp/penrose-camera.jpg");
    /** HAL pixel formats, as SurfaceUtils.getSurfaceFormat reports them. */
    private static final int BLOB = 0x21, PRIVATE = 0x22, YUV = 0x23;
    private static final Paint SMOOTH = new Paint(Paint.FILTER_BITMAP_FLAG);

    /** One open camera: the surface the real camera fills in place of the app's, and the app's own surfaces. */
    static final class Session {
        final SurfaceTexture texture = new SurfaceTexture(0);
        final Surface stand = new Surface(texture);
        final Set<Surface> outputs = new LinkedHashSet<>();
        int orientation = -1;

        Session() { texture.setDefaultBufferSize(640, 480); }
    }

    private static final Map<Object, Session> sessions = Collections.synchronizedMap(new WeakHashMap<>());
    /** A request being built -> the camera it is for and the surfaces the app named in it. */
    private static final Map<Object, Building> building = Collections.synchronizedMap(new WeakHashMap<>());
    /** Built requests and the app's surfaces for each. Found by identity: equal requests are not the same request. */
    private static final List<Built> built = new ArrayList<>();
    private static final Map<Surface, Sink> sinks = new HashMap<>();
    private static volatile WeakReference<Object> latest = new WeakReference<>(null);

    static final class Building {
        final WeakReference<Object> device;
        final Set<Surface> targets = new LinkedHashSet<>();
        Building(Object device) { this.device = new WeakReference<>(device); }
    }

    static final class Built {
        final WeakReference<CaptureRequest> request;
        final Surface[] targets;
        Built(CaptureRequest request, Surface[] targets) { this.request = new WeakReference<>(request); this.targets = targets; }
    }

    static void install() throws Exception {
        Class<?> device = Class.forName("android.hardware.camera2.impl.CameraDeviceImpl");

        Module.all(device, "createCaptureSessionInternal", Module.before(p -> {
            for (int i = 0; i < p.args.length; i++) {
                if (!(p.args[i] instanceof List)) continue;
                List<?> given = (List<?>) p.args[i];
                if (given.isEmpty()) return;
                Session s = session(p.thisObject);
                Set<Surface> before;
                synchronized (s.outputs) {
                    before = new LinkedHashSet<>(s.outputs);
                    s.outputs.clear();
                    for (Object o : given) if (o instanceof OutputConfiguration) s.outputs.addAll(((OutputConfiguration) o).getSurfaces());
                    before.removeAll(s.outputs);
                    Log.i(TAG, Module.pkg + ": session with " + s.outputs.size() + " surface(s)");
                }
                for (Surface gone : before) drop(gone);
                p.args[i] = Collections.singletonList(new OutputConfiguration(s.stand));
                return;
            }
        }));
        // Surfaces an app adds after the session exists: the camera never learns of them, we do.
        try {
            Module.all(device, "finalizeOutputConfigs", Module.before(p -> {
                Session s = session(p.thisObject);
                synchronized (s.outputs) {
                    for (Object o : (List<?>) p.args[0]) s.outputs.addAll(((OutputConfiguration) o).getSurfaces());
                }
                p.setResult(null);
            }));
        } catch (NoSuchMethodError absent) { /* a framework without late surfaces */ }

        Module.all(device, "createCaptureRequest", Module.after(p -> {
            latest = new WeakReference<>(p.thisObject);
            if (p.getResult() != null) building.put(p.getResult(), new Building(p.thisObject));
        }));
        Module.all(CaptureRequest.Builder.class, "addTarget", Module.before(p -> {
            Surface given = (Surface) p.args[0];
            Building b = of(p.thisObject);
            Session s = b == null ? null : sessions.get(b.device.get());
            if (given == null || s == null || given == s.stand) return;
            b.targets.add(given);
            p.args[0] = s.stand;
        }));
        Module.all(CaptureRequest.Builder.class, "removeTarget", Module.before(p -> {
            Surface given = (Surface) p.args[0];
            Building b = of(p.thisObject);
            Session s = b == null ? null : sessions.get(b.device.get());
            if (given == null || s == null || given == s.stand) return;
            b.targets.remove(given);
            if (b.targets.isEmpty()) p.args[0] = s.stand;
            else p.setResult(null);  // other surfaces of the app's still ride on ours
        }));
        Module.all(CaptureRequest.Builder.class, "build", Module.after(p -> {
            Building b = building.get(p.thisObject);
            if (b == null || !(p.getResult() instanceof CaptureRequest)) return;
            synchronized (built) {
                built.removeIf(e -> e.request.get() == null);
                built.add(new Built((CaptureRequest) p.getResult(), b.targets.toArray(new Surface[0])));
            }
        }));

        Module.all(Class.forName("android.hardware.camera2.impl.CameraDeviceImpl$CameraDeviceCallbacks"), "onCaptureStarted",
            Module.after(p -> {
                Object owner = outer(p.thisObject);
                shutter(owner, requestOf(owner, p.args[0]), (Long) p.args[1]);
            }));

        Module.all(device, "close", Module.after(p -> {
            Session s = sessions.remove(p.thisObject);
            if (s == null) return;
            Surface[] outputs;
            synchronized (s.outputs) { outputs = s.outputs.toArray(new Surface[0]); }
            for (Surface output : outputs) drop(output);
            s.stand.release();
            s.texture.release();
            Log.i(TAG, Module.pkg + ": camera closed");
        }));
    }

    private static Session session(Object device) {
        latest = new WeakReference<>(device);
        synchronized (sessions) {
            Session s = sessions.get(device);
            if (s == null) sessions.put(device, s = new Session());
            return s;
        }
    }

    /** The request being built by `builder`; one made before its camera was seen belongs to the latest camera. */
    private static Building of(Object builder) {
        Building b = building.get(builder);
        if (b == null && latest.get() != null) building.put(builder, b = new Building(latest.get()));
        if (b != null && b.device.get() != null) session(b.device.get());
        return b;
    }

    private static Surface[] targetsOf(CaptureRequest request) {
        synchronized (built) {
            for (Built e : built) if (e.request.get() == request) return e.targets;
        }
        return null;
    }

    // ---- which request a started frame belongs to (framework internals, read by name) ----

    private static Field outerField, callbackMap, interfaceLock;
    private static Method requestId, subsequenceId, holderRequest;
    private static boolean internalsFailed;

    private static Object outer(Object callbacks) throws Exception {
        if (outerField == null) {
            Field f = callbacks.getClass().getDeclaredField("this$0");
            f.setAccessible(true);
            outerField = f;
        }
        return outerField.get(callbacks);
    }

    private static CaptureRequest requestOf(Object device, Object extras) {
        if (internalsFailed) return null;
        try {
            if (callbackMap == null) {
                requestId = extras.getClass().getMethod("getRequestId");
                subsequenceId = extras.getClass().getMethod("getSubsequenceId");
                interfaceLock = device.getClass().getDeclaredField("mInterfaceLock");
                interfaceLock.setAccessible(true);
                Field map = device.getClass().getDeclaredField("mCaptureCallbackMap");
                map.setAccessible(true);
                callbackMap = map;
            }
            Object holder;
            synchronized (interfaceLock.get(device)) {
                holder = ((SparseArray<?>) callbackMap.get(device)).get((Integer) requestId.invoke(extras));
            }
            if (holder == null) return null;
            if (holderRequest == null) {
                Method m = holder.getClass().getDeclaredMethod("getRequest", int.class);
                m.setAccessible(true);
                holderRequest = m;
            }
            return (CaptureRequest) holderRequest.invoke(holder, (Integer) subsequenceId.invoke(extras));
        } catch (Throwable t) {
            internalsFailed = true;
            Problems.record("camera_feed", "request_of", t);
            return null;
        }
    }

    // ---- frames ----

    /** The camera started a frame for `request`: its surfaces get our picture. A request we never saw built
     * (the framework makes its own for high-speed video) feeds every surface but the photo ones. */
    private static void shutter(Object device, CaptureRequest request, long timestamp) {
        Session s = sessions.get(device);
        if (s == null) return;
        Surface[] targets = request == null ? null : targetsOf(request);
        boolean named = targets != null;
        Set<Surface> current;
        synchronized (s.outputs) { current = new LinkedHashSet<>(s.outputs); }
        if (!named) targets = current.toArray(new Surface[0]);
        if (s.orientation < 0) s.orientation = orientation(device);
        for (Surface target : targets) {
            if (!current.contains(target)) continue;  // a frame of the session before this one
            Sink sink = sink(target);
            if (sink == null || (!named && sink instanceof BlobSink)) continue;
            sink.offer(request, s.orientation, timestamp);
        }
    }

    private static int orientation(Object device) {
        try {
            Context app = (Context) Class.forName("android.app.ActivityThread").getMethod("currentApplication").invoke(null);
            Integer degrees = app.getSystemService(CameraManager.class)
                .getCameraCharacteristics(((CameraDevice) device).getId()).get(CameraCharacteristics.SENSOR_ORIENTATION);
            return degrees == null ? 90 : degrees;
        } catch (Throwable t) {
            Problems.record("camera_feed", "orientation", t);
            return 90;
        }
    }

    private static Method surfaceFormat, surfaceSize;

    private static Sink sink(Surface surface) {
        synchronized (sinks) {
            if (sinks.containsKey(surface)) return sinks.get(surface);
            Sink made = null;
            try {
                if (surfaceFormat == null) {
                    Class<?> utils = Class.forName("android.hardware.camera2.utils.SurfaceUtils");
                    surfaceSize = utils.getMethod("getSurfaceSize", Surface.class);
                    surfaceFormat = utils.getMethod("getSurfaceFormat", Surface.class);
                }
                int format = (Integer) surfaceFormat.invoke(null, surface);
                if (format == PRIVATE) made = new PreviewSink(surface, false);
                else if (format == YUV) made = new YuvSink(surface);
                else if (format == BLOB && Build.VERSION.SDK_INT >= 33) made = new BlobSink(surface, (Size) surfaceSize.invoke(null, surface));
                Log.i(TAG, Module.pkg + ": surface format 0x" + Integer.toHexString(format) + " " + surfaceSize.invoke(null, surface)
                    + (made == null ? ", not fed" : ", fed as " + made.getClass().getSimpleName()));
            } catch (Throwable t) {
                Problems.record("camera_feed", "surface", t);
            }
            sinks.put(surface, made);
            return made;
        }
    }

    private static void drop(Surface surface) {
        Sink sink;
        synchronized (sinks) { sink = sinks.remove(surface); }
        if (sink != null) sink.end();
    }

    /** One surface of the app's and how our picture gets into it. Each has its own thread: a reader the app
     * does not empty blocks its writer, and must not hold up the preview. */
    abstract static class Sink {
        final Surface surface;
        private final HandlerThread thread = new HandlerThread("relay-camera");
        private final Handler handler;
        private final AtomicInteger waiting = new AtomicInteger();
        private int failures, frames;
        private volatile boolean dead;

        Sink(Surface surface) {
            this.surface = surface;
            thread.setDaemon(true);
            thread.start();
            handler = new Handler(thread.getLooper());
        }

        /** Photos are never skipped; a moving picture skips frames it has no time for. */
        boolean every() { return false; }

        void offer(CaptureRequest request, int orientation, long timestamp) {
            if (dead || (!every() && waiting.get() >= 4)) return;
            waiting.incrementAndGet();
            handler.post(() -> {
                try {
                    Picture picture = Picture.current();
                    push(picture, orientation, timestamp, request);
                    failures = 0;
                    if (frames++ == 0) Log.i(TAG, Module.pkg + ": first frame into " + getClass().getSimpleName());
                } catch (Throwable t) {
                    if (failures++ == 0) Problems.record("camera_feed", getClass().getSimpleName(), t);
                    if (failures >= 30) dead = true;  // the app let go of the surface
                } finally {
                    waiting.decrementAndGet();
                }
            });
        }

        void end() {
            dead = true;
            handler.post(() -> { try { close(); } catch (Throwable ignored) { } thread.quitSafely(); });
        }

        abstract void push(Picture picture, int orientation, long timestamp, CaptureRequest request) throws Exception;
        void close() { }
    }

    /** A preview or a video encoder: drawn. The camera marks its buffers "turn by the sensor's angle" and the
     * system turns them; ours carry no such mark, so the picture is drawn already upright, stretched over the
     * buffer the way the turned one would lie in the view. */
    static final class PreviewSink extends Sink {
        /** The surface is as large as the view and nothing turns it (the old API's preview): drawn as it is seen. */
        private final boolean direct;
        private Bitmap frame;
        private long stamp = -1;
        private int w, h;

        PreviewSink(Surface surface, boolean direct) { super(surface); this.direct = direct; }

        @Override void push(Picture picture, int orientation, long timestamp, CaptureRequest request) {
            Canvas canvas;
            try { canvas = surface.lockHardwareCanvas(); } catch (Throwable t) { canvas = surface.lockCanvas(null); }
            try {
                int cw = canvas.getWidth(), ch = canvas.getHeight();
                if (frame == null || stamp != picture.stamp || cw != w || ch != h) {
                    boolean turned = !direct && orientation % 180 != 0;
                    frame = upright(picture.bitmap, turned ? ch : cw, turned ? cw : ch);
                    stamp = picture.stamp; w = cw; h = ch;
                }
                canvas.drawBitmap(frame, null, new Rect(0, 0, cw, ch), SMOOTH);
            } finally {
                surface.unlockCanvasAndPost(canvas);
            }
        }
    }

    /** An image reader for analysis (a QR scanner, a video call): YUV planes, lying as the sensor would see them. */
    static final class YuvSink extends Sink {
        private ImageWriter writer;
        private byte[] y, u, v;
        private long stamp = -1;
        private int w, h;

        YuvSink(Surface surface) { super(surface); }

        @Override void push(Picture picture, int orientation, long timestamp, CaptureRequest request) {
            if (writer == null) writer = ImageWriter.newInstance(surface, 2);
            Image image = writer.dequeueInputImage();
            try {
                int iw = image.getWidth(), ih = image.getHeight();
                if (y == null || stamp != picture.stamp || iw != w || ih != h) {
                    byte[][] planes = planes(asSensor(picture.bitmap, iw, ih, orientation));
                    y = planes[0]; u = planes[1]; v = planes[2];
                    stamp = picture.stamp; w = iw; h = ih;
                }
                Image.Plane[] planes = image.getPlanes();
                fill(planes[0], y, w, h);
                fill(planes[1], u, w / 2, h / 2);
                fill(planes[2], v, w / 2, h / 2);
                image.setTimestamp(timestamp);
            } catch (Throwable t) {
                image.close();
                throw t;
            }
            writer.queueInputImage(image);
        }

        /** The two colour planes may be one stretch of memory, each owning every other byte: write byte by byte. */
        private static void fill(Image.Plane plane, byte[] data, int width, int height) {
            ByteBuffer buffer = plane.getBuffer();
            int rowStride = plane.getRowStride(), step = plane.getPixelStride();
            for (int row = 0; row < height; row++) {
                if (step == 1) {
                    buffer.position(row * rowStride);
                    buffer.put(data, row * width, width);
                } else {
                    int at = row * rowStride, from = row * width;
                    for (int col = 0; col < width; col++) buffer.put(at + col * step, data[from + col]);
                }
            }
        }

        @Override void close() { if (writer != null) writer.close(); }
    }

    /** A photo reader: a JPEG, lying as the sensor would see it, its EXIF saying how the app asked it turned.
     * A reader finds the JPEG's length in a note at the end of the buffer, the one the camera writes. */
    static final class BlobSink extends Sink {
        private final Size size;
        private ImageWriter writer;
        private int room;
        private byte[] jpeg;
        private long stamp = -1;
        private int turned = -1;

        BlobSink(Surface surface, Size size) { super(surface); this.size = size; }

        @Override boolean every() { return true; }

        @Override void push(Picture picture, int orientation, long timestamp, CaptureRequest request) {
            Integer asked = request == null ? null : request.get(CaptureRequest.JPEG_ORIENTATION);
            int turn = asked == null ? 0 : ((asked % 360) + 360) % 360;
            if (jpeg == null || stamp != picture.stamp || turn != turned) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                asSensor(picture.bitmap, size.getWidth(), size.getHeight(), orientation).compress(Bitmap.CompressFormat.JPEG, 90, out);
                jpeg = withOrientation(out.toByteArray(), turn);
                stamp = picture.stamp; turned = turn;
            }
            for (int attempt = 0; ; attempt++) {
                if (writer == null) {
                    room = Math.max(jpeg.length * 2, 1 << 20);
                    writer = new ImageWriter.Builder(surface).setWidthAndHeight(room, 1).setImageFormat(ImageFormat.JPEG)
                        .setMaxImages(2).build();
                }
                Image image = writer.dequeueInputImage();
                ByteBuffer buffer = image.getPlanes()[0].getBuffer();
                // A buffer that comes round again still has the last note in it, and is as long as that says.
                if (buffer.capacity() < jpeg.length && attempt == 0) {
                    image.close();
                    writer.close();
                    writer = null;
                    continue;
                }
                buffer.position(0);
                buffer.put(jpeg, 0, Math.min(jpeg.length, buffer.capacity()));
                if (buffer.capacity() >= jpeg.length + 8) {
                    buffer.order(ByteOrder.LITTLE_ENDIAN);
                    buffer.putShort(buffer.capacity() - 8, (short) 0x00FF);  // CameraBlobId::JPEG
                    buffer.putShort(buffer.capacity() - 6, (short) 0);
                    buffer.putInt(buffer.capacity() - 4, jpeg.length);
                }
                image.setTimestamp(timestamp);
                writer.queueInputImage(image);
                return;
            }
        }

        @Override void close() { if (writer != null) writer.close(); }
    }

    /** `bitmap` as YUV 4:2:0: its brightness plane, then the two colour planes at half the size each way. */
    static byte[][] planes(Bitmap bitmap) {
        int bw = bitmap.getWidth(), bh = bitmap.getHeight();
        int[] pixels = new int[bw * bh];
        bitmap.getPixels(pixels, 0, bw, 0, 0, bw, bh);
        byte[] y = new byte[bw * bh], u = new byte[(bw / 2) * (bh / 2)], v = new byte[u.length];
        for (int row = 0; row < bh; row++) {
            for (int col = 0; col < bw; col++) {
                int c = pixels[row * bw + col], r = (c >> 16) & 255, g = (c >> 8) & 255, b = c & 255;
                y[row * bw + col] = (byte) (((66 * r + 129 * g + 25 * b + 128) >> 8) + 16);
                if ((row & 1) == 0 && (col & 1) == 0 && row / 2 < bh / 2 && col / 2 < bw / 2) {
                    int at = (row / 2) * (bw / 2) + col / 2;
                    u[at] = (byte) (((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128);
                    v[at] = (byte) (((112 * r - 94 * g - 18 * b + 128) >> 8) + 128);
                }
            }
        }
        return new byte[][] {y, u, v};
    }

    // ---- the old camera API ----

    /** One android.hardware.Camera: the texture its preview really goes to, and the app's own preview surface. */
    static final class Legacy {
        final SurfaceTexture stand = new SurfaceTexture(0);
        int id, orientation = -1;
        Surface display;
        boolean ours, swapping, previewing;
        PreviewSink sink;
        android.hardware.Camera.Size size;
        int format;
        byte[] frame;
        long stamp = -1;
    }

    private static final Map<Object, Legacy> legacies = Collections.synchronizedMap(new WeakHashMap<>());
    private static Handler ticker;
    private static final int NV21 = 17, YV12 = 0x32315659;
    private static final int TICK_MS = 100;  // the old API reports no frames of its own: the preview is drawn on a clock

    @SuppressWarnings("deprecation")
    static void installLegacy() throws Exception {
        Class<?> camera = android.hardware.Camera.class;
        Module.all(camera, "open", Module.after(p -> {
            if (p.getResult() != null) legacy(p.getResult()).id = p.args.length > 0 && p.args[0] instanceof Integer ? (Integer) p.args[0] : 0;
        }));
        Module.all(camera, "setPreviewDisplay", Module.before(p -> {
            Legacy l = legacy(p.thisObject);
            android.view.SurfaceHolder holder = (android.view.SurfaceHolder) p.args[0];
            show(l, holder == null ? null : holder.getSurface(), false);
            l.swapping = true;
            try {
                ((android.hardware.Camera) p.thisObject).setPreviewTexture(holder == null ? null : l.stand);
            } finally {
                l.swapping = false;
            }
            p.setResult(null);
        }));
        Module.all(camera, "setPreviewTexture", Module.before(p -> {
            Legacy l = legacy(p.thisObject);
            if (l.swapping) return;
            SurfaceTexture given = (SurfaceTexture) p.args[0];
            show(l, given == null ? null : new Surface(given), true);
            if (given != null) p.args[0] = l.stand;
        }));
        Module.all(camera, "startPreview", Module.after(p -> {
            Legacy l = legacy(p.thisObject);
            if (l.previewing) return;
            l.previewing = true;
            Log.i(TAG, Module.pkg + ": old camera API, preview started");
            tick(l);
        }));
        Module.all(camera, "stopPreview", Module.before(p -> legacy(p.thisObject).previewing = false));
        Module.all(camera, "release", Module.before(p -> {
            Legacy l = legacies.remove(p.thisObject);
            if (l == null) return;
            l.previewing = false;
            show(l, null, false);
            l.stand.release();
        }));
        Module.all(camera, "setParameters", Module.after(p -> legacy(p.thisObject).size = null));

        // The frames the app asked to be handed: the camera's own, with our picture written over them.
        XC_MethodHook frames = Module.before(p -> {
            Object given = p.args[0];
            if (given instanceof android.hardware.Camera.PreviewCallback && !(given instanceof Frames)) {
                p.args[0] = new Frames(legacy(p.thisObject), (android.hardware.Camera.PreviewCallback) given);
            }
        });
        for (String setter : new String[] {"setPreviewCallback", "setOneShotPreviewCallback", "setPreviewCallbackWithBuffer"}) {
            Module.all(camera, setter, frames);
        }
        Module.all(camera, "takePicture", Module.before(p -> {
            int last = p.args.length - 1;
            if (last >= 0 && p.args[last] instanceof android.hardware.Camera.PictureCallback && !(p.args[last] instanceof Shot)) {
                p.args[last] = new Shot(legacy(p.thisObject), (android.hardware.Camera.PictureCallback) p.args[last]);
            }
        }));
    }

    private static Legacy legacy(Object camera) {
        synchronized (legacies) {
            Legacy l = legacies.get(camera);
            if (l == null) legacies.put(camera, l = new Legacy());
            return l;
        }
    }

    /** The app's preview surface is now `surface` (null: none); the one before it is let go. */
    private static void show(Legacy l, Surface surface, boolean ours) {
        if (l.sink != null) l.sink.end();
        if (l.ours && l.display != null) l.display.release();
        l.display = surface;
        l.ours = ours;
        l.sink = surface == null ? null : new PreviewSink(surface, true);
    }

    private static synchronized Handler ticker() {
        if (ticker == null) {
            HandlerThread thread = new HandlerThread("relay-camera-clock");
            thread.setDaemon(true);
            thread.start();
            ticker = new Handler(thread.getLooper());
        }
        return ticker;
    }

    private static void tick(Legacy l) {
        if (!l.previewing) return;
        PreviewSink sink = l.sink;
        if (sink != null) sink.offer(null, 0, 0);
        ticker().postDelayed(() -> tick(l), TICK_MS);
    }

    @SuppressWarnings("deprecation")
    private static int orientation(Legacy l) {
        if (l.orientation < 0) {
            try {
                android.hardware.Camera.CameraInfo info = new android.hardware.Camera.CameraInfo();
                android.hardware.Camera.getCameraInfo(l.id, info);
                l.orientation = info.orientation;
            } catch (Throwable t) {
                l.orientation = 90;
            }
        }
        return l.orientation;
    }

    /** A preview callback of the app's: each frame the camera hands it is ours by the time it reads it. */
    @SuppressWarnings("deprecation")
    static final class Frames implements android.hardware.Camera.PreviewCallback {
        private final Legacy legacy;
        private final android.hardware.Camera.PreviewCallback app;
        private boolean failed;

        Frames(Legacy legacy, android.hardware.Camera.PreviewCallback app) { this.legacy = legacy; this.app = app; }

        @Override public void onPreviewFrame(byte[] data, android.hardware.Camera camera) {
            try {
                if (data != null) paint(legacy, data, camera);
            } catch (Throwable t) {
                if (!failed) Problems.record("camera_feed", "old_api_frame", t);
                failed = true;
            }
            app.onPreviewFrame(data, camera);
        }
    }

    /** Our picture over the camera's frame in `data`, in the layout the app asked its frames in. */
    @SuppressWarnings("deprecation")
    private static void paint(Legacy l, byte[] data, android.hardware.Camera camera) {
        if (l.size == null) {
            android.hardware.Camera.Parameters asked = camera.getParameters();
            l.size = asked.getPreviewSize();
            l.format = asked.getPreviewFormat();
            l.frame = null;
        }
        int w = l.size.width, h = l.size.height;
        Picture picture = Picture.current();
        if (l.frame == null || l.stamp != picture.stamp) {
            byte[][] planes = planes(asSensor(picture.bitmap, w, h, orientation(l)));
            byte[] y = planes[0], u = planes[1], v = planes[2];
            byte[] frame = null;
            if (l.format == NV21) {
                frame = new byte[w * h + 2 * u.length];
                System.arraycopy(y, 0, frame, 0, y.length);
                for (int i = 0, at = w * h; i < u.length; i++) { frame[at++] = v[i]; frame[at++] = u[i]; }
            } else if (l.format == YV12) {
                int yStride = (w + 15) / 16 * 16, cStride = (yStride / 2 + 15) / 16 * 16;
                frame = new byte[yStride * h + cStride * h];
                for (int row = 0; row < h; row++) System.arraycopy(y, row * w, frame, row * yStride, w);
                for (int row = 0; row < h / 2; row++) {
                    System.arraycopy(v, row * (w / 2), frame, yStride * h + row * cStride, w / 2);
                    System.arraycopy(u, row * (w / 2), frame, yStride * h + cStride * (h / 2) + row * cStride, w / 2);
                }
            }
            if (l.frame == null) Log.i(TAG, Module.pkg + ": old camera API, frames " + w + "x" + h + " format " + l.format
                + (frame == null ? ", not fed" : ""));
            l.frame = frame == null ? new byte[0] : frame;
            l.stamp = picture.stamp;
        }
        if (l.frame.length > 0 && l.frame.length <= data.length) System.arraycopy(l.frame, 0, data, 0, l.frame.length);
        else if (l.frame.length > data.length) l.size = null;  // the app changed its preview: read it again
    }

    /** The photo callback of the app's: handed our picture as the JPEG, of the size and turn it asked for. */
    @SuppressWarnings("deprecation")
    static final class Shot implements android.hardware.Camera.PictureCallback {
        private final Legacy legacy;
        private final android.hardware.Camera.PictureCallback app;

        Shot(Legacy legacy, android.hardware.Camera.PictureCallback app) { this.legacy = legacy; this.app = app; }

        @Override public void onPictureTaken(byte[] data, android.hardware.Camera camera) {
            byte[] ours = data;
            try {
                android.hardware.Camera.Parameters asked = camera.getParameters();
                android.hardware.Camera.Size size = asked.getPictureSize();
                int turn = 0;
                try { turn = ((asked.getInt("rotation") % 360) + 360) % 360; } catch (Throwable none) { /* not set */ }
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                asSensor(Picture.current().bitmap, size.width, size.height, orientation(legacy)).compress(Bitmap.CompressFormat.JPEG, 90, out);
                ours = withOrientation(out.toByteArray(), turn);
            } catch (Throwable t) {
                Problems.record("camera_feed", "old_api_photo", t);
            }
            app.onPictureTaken(ours, camera);
        }
    }

    /** `jpeg` with an EXIF block that says "turn by `degrees`" put in after its first marker. */
    static byte[] withOrientation(byte[] jpeg, int degrees) {
        int value = degrees == 90 ? 6 : degrees == 180 ? 3 : degrees == 270 ? 8 : 1;
        byte[] exif = {
            (byte) 0xFF, (byte) 0xE1, 0, 34, 'E', 'x', 'i', 'f', 0, 0,
            'I', 'I', 42, 0, 8, 0, 0, 0,          // little-endian TIFF, first directory at 8
            1, 0,                                  // one entry
            0x12, 0x01, 3, 0, 1, 0, 0, 0, (byte) value, 0, 0, 0,  // 0x0112 Orientation, SHORT, count 1
            0, 0, 0, 0,                            // no next directory
        };
        byte[] out = new byte[jpeg.length + exif.length];
        System.arraycopy(jpeg, 0, out, 0, 2);
        System.arraycopy(exif, 0, out, 2, exif.length);
        System.arraycopy(jpeg, 2, out, 2 + exif.length, jpeg.length - 2);
        return out;
    }

    /** `picture` whole and centred on black, in a frame of `width` x `height` as a person would look at it. */
    static Bitmap upright(Bitmap picture, int width, int height) {
        Bitmap out = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
        Canvas canvas = new Canvas(out);
        canvas.drawColor(Color.BLACK);
        float scale = Math.min(width / (float) picture.getWidth(), height / (float) picture.getHeight());
        float pw = picture.getWidth() * scale, ph = picture.getHeight() * scale;
        canvas.drawBitmap(picture, null, new RectF((width - pw) / 2, (height - ph) / 2, (width + pw) / 2, (height + ph) / 2), SMOOTH);
        return out;
    }

    /** The upright frame as a sensor mounted at `orientation` degrees delivers it: the app turns it back. */
    static Bitmap asSensor(Bitmap picture, int width, int height, int orientation) {
        boolean turned = orientation % 180 != 0;
        Bitmap frame = upright(picture, turned ? height : width, turned ? width : height);
        if (orientation % 360 == 0) return frame;
        Bitmap out = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
        Canvas canvas = new Canvas(out);
        canvas.translate(width / 2f, height / 2f);
        canvas.rotate(-orientation);
        canvas.drawBitmap(frame, -frame.getWidth() / 2f, -frame.getHeight() / 2f, null);
        return out;
    }

    /** The picture to show now. `stamp` changes when the picture does. */
    static final class Picture {
        final Bitmap bitmap;
        final long stamp;
        private static Picture now;
        private static long looked;

        Picture(Bitmap bitmap, long stamp) { this.bitmap = bitmap; this.stamp = stamp; }

        static synchronized Picture current() {
            long time = SystemClock.uptimeMillis();
            if (now != null && time - looked < 30) return now;
            looked = time;
            long stamp = PICTURE.lastModified() * 31 + PICTURE.length();
            if (now != null && now.stamp == stamp) return now;
            Bitmap bitmap = null;
            if (PICTURE.length() > 0) {
                BitmapFactory.Options bounds = new BitmapFactory.Options();
                bounds.inJustDecodeBounds = true;
                BitmapFactory.decodeFile(PICTURE.getPath(), bounds);
                BitmapFactory.Options options = new BitmapFactory.Options();
                options.inSampleSize = 1;
                while (Math.max(bounds.outWidth, bounds.outHeight) / options.inSampleSize > 2600) options.inSampleSize *= 2;
                bitmap = BitmapFactory.decodeFile(PICTURE.getPath(), options);
                if (bitmap == null) Log.i(TAG, Module.pkg + ": the picture could not be read");
            }
            return now = new Picture(bitmap != null ? bitmap : nothing(), stamp);
        }

        private static Bitmap nothing() {
            Bitmap out = Bitmap.createBitmap(1080, 1440, Bitmap.Config.ARGB_8888);
            Canvas canvas = new Canvas(out);
            canvas.drawColor(0xFF1F1F1F);
            Paint text = new Paint(Paint.ANTI_ALIAS_FLAG);
            text.setColor(0xFFE0E0E0);
            text.setTextAlign(Paint.Align.CENTER);
            text.setTextSize(64);
            canvas.drawText("Nothing on the camera yet", 540, 690, text);
            text.setTextSize(44);
            canvas.drawText("Add a photo or start your camera in penrose", 540, 770, text);
            return out;
        }
    }
}
