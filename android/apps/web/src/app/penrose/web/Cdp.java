package app.penrose.web;

import android.os.ParcelFileDescriptor;
import android.util.Base64;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.DataInputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/** One DevTools connection to Chrome: a web socket over the connection Chrome handed over (Chrome.java). Calls may come
 *  from several threads; each waits for its own answer. */
final class Cdp implements Closeable {
    /** Chrome refused, went away or did not answer in time. */
    static final class Failed extends Exception {
        final boolean gone;
        Failed(String why, boolean gone) { super(why); this.gone = gone; }
    }

    interface Listener { void event(String method, JSONObject params); }

    private static final SecureRandom RANDOM = new SecureRandom();
    private final ParcelFileDescriptor fd;
    private final DataInputStream in;
    private final OutputStream out;
    private final AtomicInteger ids = new AtomicInteger();
    private final Map<Integer, ArrayBlockingQueue<JSONObject>> waiting = new ConcurrentHashMap<>();
    private final Map<String, Listener> listeners = new ConcurrentHashMap<>();
    private volatile boolean closed;

    /** @param path of the browser's web socket, as /json/version gives it */
    Cdp(ParcelFileDescriptor fd, String path) throws IOException {
        this.fd = fd;
        in = new DataInputStream(new BufferedInputStream(new ParcelFileDescriptor.AutoCloseInputStream(fd), 1 << 16));
        out = new ParcelFileDescriptor.AutoCloseOutputStream(fd);
        byte[] key = new byte[16];
        RANDOM.nextBytes(key);
        out.write(("GET " + path + " HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: "
            + Base64.encodeToString(key, Base64.NO_WRAP) + "\r\nSec-WebSocket-Version: 13\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
        String head = head(in);
        if (!head.startsWith("HTTP/1.1 101")) throw new IOException("Chrome refused the connection: " + head.split("\r\n")[0]);
        Thread t = new Thread(this::listen, "chrome");
        t.setDaemon(true);
        t.start();
    }

    /** What /json/version answers on a connection of its own. */
    static JSONObject version(ParcelFileDescriptor fd) throws IOException, JSONException {
        try (OutputStream out = new ParcelFileDescriptor.AutoCloseOutputStream(fd); InputStream in = new ParcelFileDescriptor.AutoCloseInputStream(fd)) {
            out.write("GET /json/version HTTP/1.1\r\nHost: localhost\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
            int length = 0;
            for (String line : head(in).split("\r\n")) {
                if (line.toLowerCase().startsWith("content-length:")) length = Integer.parseInt(line.substring(15).trim());
            }
            byte[] body = new byte[length];
            new DataInputStream(in).readFully(body);
            return new JSONObject(new String(body, StandardCharsets.UTF_8));
        }
    }

    private static String head(InputStream in) throws IOException {
        StringBuilder b = new StringBuilder();
        while (b.length() < 4 || !b.substring(b.length() - 4).equals("\r\n\r\n")) {
            int c = in.read();
            if (c < 0) throw new EOFException("Chrome closed the connection");
            b.append((char) c);
        }
        return b.toString();
    }

    boolean open() { return !closed; }

    void listen(String session, Listener to) { listeners.put(session, to); }

    void forget(String session) { listeners.remove(session); }

    JSONObject call(String session, String method, JSONObject params, long ms) throws Failed {
        int id = ids.incrementAndGet();
        ArrayBlockingQueue<JSONObject> answer = new ArrayBlockingQueue<>(1);
        waiting.put(id, answer);
        try {
            JSONObject message = new JSONObject().put("id", id).put("method", method).put("params", params == null ? new JSONObject() : params);
            if (session != null) message.put("sessionId", session);
            if (closed) throw new Failed("Chrome closed the connection", true);
            send(1, message.toString().getBytes(StandardCharsets.UTF_8));
            JSONObject got = answer.poll(ms, TimeUnit.MILLISECONDS);
            if (got == null) throw new Failed("no answer to " + method + " in " + ms / 1000 + " s", false);
            if (got.has("gone")) throw new Failed("Chrome closed the connection", true);
            if (got.has("error")) throw new Failed(got.getJSONObject("error").optString("message", method + " refused"), false);
            return got.optJSONObject("result") == null ? new JSONObject() : got.getJSONObject("result");
        } catch (IOException e) {
            close();
            throw new Failed("Chrome closed the connection", true);
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        } catch (InterruptedException e) {
            throw new Failed("interrupted", false);
        } finally {
            waiting.remove(id);
        }
    }

    private void send(int kind, byte[] body) throws IOException {
        byte[] mask = new byte[4];
        RANDOM.nextBytes(mask);
        ByteArrayOutputStream frame = new ByteArrayOutputStream(body.length + 14);
        frame.write(0x80 | kind);
        if (body.length < 126) {
            frame.write(0x80 | body.length);
        } else if (body.length < 65536) {
            frame.write(0x80 | 126);
            frame.write(body.length >> 8);
            frame.write(body.length);
        } else {
            frame.write(0x80 | 127);
            for (int shift = 56; shift >= 0; shift -= 8) frame.write((int) ((long) body.length >> shift));
        }
        frame.write(mask);
        byte[] masked = new byte[body.length];
        for (int i = 0; i < body.length; i++) masked[i] = (byte) (body[i] ^ mask[i & 3]);
        frame.write(masked);
        synchronized (out) {
            out.write(frame.toByteArray());
        }
    }

    private void listen() {
        try {
            ByteArrayOutputStream whole = new ByteArrayOutputStream();
            while (true) {
                int first = in.readUnsignedByte(), kind = first & 15;
                long length = in.readUnsignedByte() & 127;
                if (length == 126) length = in.readUnsignedShort();
                else if (length == 127) length = in.readLong();
                byte[] body = new byte[(int) length];
                in.readFully(body);
                if (kind == 8) break;
                if (kind == 9) { send(10, body); continue; }
                if (kind == 10) continue;
                whole.write(body);
                if ((first & 128) == 0) continue;
                JSONObject message = new JSONObject(new String(whole.toByteArray(), StandardCharsets.UTF_8));
                whole.reset();
                if (message.has("id")) {
                    ArrayBlockingQueue<JSONObject> to = waiting.get(message.getInt("id"));
                    if (to != null) to.offer(message);
                } else {
                    Listener to = listeners.get(message.optString("sessionId"));
                    if (to != null) to.event(message.optString("method"), message.optJSONObject("params"));
                }
            }
        } catch (IOException | JSONException e) {
            // it ends here either way
        }
        close();
    }

    @Override
    public void close() {
        closed = true;
        try {
            fd.close();
        } catch (IOException e) {
            // closed already
        }
        for (ArrayBlockingQueue<JSONObject> each : waiting.values()) {
            try {
                each.offer(new JSONObject().put("gone", true));
            } catch (JSONException e) {
                throw new IllegalStateException(e);
            }
        }
    }
}
