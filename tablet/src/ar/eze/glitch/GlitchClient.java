package ar.eze.glitch;

import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/** Sends the tablet's answers and menu actions to the PC, off the main thread. */
final class GlitchClient {
    interface Done {
        void run(boolean ok, String error);
    }

    private static GlitchHost host;
    private static Handler worker;
    private static final Handler main = new Handler(Looper.getMainLooper());

    static synchronized void init(GlitchHost glitchHost) {
        host = glitchHost;
        if (worker == null) {
            HandlerThread thread = new HandlerThread("glitch-send");
            thread.start();
            worker = new Handler(thread.getLooper());
        }
    }

    static String key() {
        GlitchHost current = host;
        return current == null ? "" : current.key();
    }

    static void answer(String cardId, JSONObject body, Done done) {
        PetModel.answered(cardId);
        try {
            body.put("id", cardId);
        } catch (Exception ignored) {
        }
        post("/answer", body, done);
    }

    static void action(String name, Done done) {
        JSONObject body = new JSONObject();
        try {
            body.put("action", name);
        } catch (Exception ignored) {
        }
        post("/action", body, done);
    }

    /** Asks the PC to bring forward one of the chats it listed. */
    static void focusChat(String chat, Done done) {
        JSONObject body = new JSONObject();
        try {
            body.put("action", "focus");
            body.put("chat", chat);
        } catch (Exception ignored) {
        }
        post("/action", body, done);
    }

    /** Asks the PC to open one of the apps it listed. */
    static void open(String app, Done done) {
        JSONObject body = new JSONObject();
        try {
            body.put("action", "open");
            body.put("app", app);
        } catch (Exception ignored) {
        }
        post("/action", body, done);
    }

    /** Asks the PC to end one of the apps it listed, like the Task Manager does. */
    static void close(String app, Done done) {
        JSONObject body = new JSONObject();
        try {
            body.put("action", "close");
            body.put("app", app);
        } catch (Exception ignored) {
        }
        post("/action", body, done);
    }

    private static volatile boolean fetchingTasks;
    // Read on the worker only: icon version -> picture, and when one failed.
    private static final java.util.HashMap<String, android.graphics.Bitmap> taskIcons = new java.util.HashMap<>();
    private static final java.util.HashMap<String, Long> taskIconFailed = new java.util.HashMap<>();

    /** Reads the apps the PC can close, then the icons it has not seen. One at a time. */
    static void fetchTasks() {
        final GlitchHost current = host;
        if (current == null || worker == null || fetchingTasks) {
            return;
        }
        fetchingTasks = true;
        worker.post(new Runnable() {
            @Override
            public void run() {
                try {
                    String pc = current.current();
                    String key = current.key();
                    if (!GlitchHost.valid(pc) || key.length() == 0) {
                        return;
                    }
                    byte[] data = get(pc, key, "/apps", 4000);
                    if (data == null) {
                        return;
                    }
                    JSONArray list = new JSONObject(new String(data, "UTF-8")).optJSONArray("apps");
                    java.util.ArrayList<PetModel.Task> found = new java.util.ArrayList<>();
                    for (int i = 0; list != null && i < list.length(); i++) {
                        JSONObject item = list.optJSONObject(i);
                        if (item == null || item.optString("id").length() == 0) {
                            continue;
                        }
                        PetModel.Task task = new PetModel.Task(item.optString("id"),
                                item.optString("label", "?"), item.optString("icon", ""),
                                item.optLong("memory", 0), item.optDouble("cpu", 0),
                                item.optBoolean("background", false));
                        task.bitmap = taskIcons.get(task.icon);
                        found.add(task);
                    }
                    PetModel.publishTasks(found.toArray(new PetModel.Task[0]));
                    long now = android.os.SystemClock.uptimeMillis();
                    for (PetModel.Task task : found) {
                        if (task.bitmap != null || task.icon.length() == 0) {
                            continue;
                        }
                        Long failed = taskIconFailed.get(task.icon);
                        if (failed != null && now - failed < 60000) {
                            continue;
                        }
                        byte[] png = get(pc, key, "/app-icon/" + task.icon, 1500);
                        android.graphics.Bitmap bitmap = png == null ? null
                                : android.graphics.BitmapFactory.decodeByteArray(png, 0, png.length);
                        if (bitmap == null) {
                            taskIconFailed.put(task.icon, now);
                        } else {
                            taskIcons.put(task.icon, bitmap);
                            task.bitmap = bitmap;
                        }
                    }
                } catch (Exception error) {
                    Log.e("Glitch", "apps", error);
                } finally {
                    fetchingTasks = false;
                }
            }
        });
    }

    private static byte[] get(String pc, String key, String path, int timeout) {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL("http://" + pc + ":4747" + path).openConnection();
            connection.setConnectTimeout(1500);
            connection.setReadTimeout(timeout);
            connection.setUseCaches(false);
            connection.setRequestProperty("X-Glitch-Key", key);
            if (connection.getResponseCode() != 200) {
                return null;
            }
            InputStream in = connection.getInputStream();
            try {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buffer = new byte[8192];
                int read;
                while ((read = in.read(buffer)) > 0) {
                    out.write(buffer, 0, read);
                }
                return out.toByteArray();
            } finally {
                in.close();
            }
        } catch (Exception error) {
            Log.e("Glitch", "get " + path, error);
            return null;
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private static void post(final String path, final JSONObject body, final Done done) {
        final GlitchHost current = host;
        if (current == null || worker == null) {
            finish(done, false, "no pc");
            return;
        }
        worker.post(new Runnable() {
            @Override
            public void run() {
                String pc = current.current();
                String key = current.key();
                if (!GlitchHost.valid(pc) || key.length() == 0) {
                    finish(done, false, "no pc");
                    return;
                }
                HttpURLConnection connection = null;
                try {
                    connection = (HttpURLConnection) new URL("http://" + pc + ":4747" + path).openConnection();
                    connection.setConnectTimeout(1500);
                    // Bringing a window forward can take a moment on the PC.
                    connection.setReadTimeout(4000);
                    connection.setDoOutput(true);
                    connection.setRequestMethod("POST");
                    connection.setRequestProperty("Content-Type", "application/json");
                    connection.setRequestProperty("X-Glitch-Key", key);
                    byte[] data = body.toString().getBytes("UTF-8");
                    connection.setFixedLengthStreamingMode(data.length);
                    OutputStream out = connection.getOutputStream();
                    out.write(data);
                    out.close();
                    int code = connection.getResponseCode();
                    Log.i("Glitch", "sent " + path + " " + code);
                    String error = code == 200 ? "" : "http " + code;
                    if (code == 409) {
                        // The PC says why: "http 409:gone".
                        try {
                            InputStream in = connection.getErrorStream();
                            byte[] reply = new byte[512];
                            int read = in == null ? -1 : in.read(reply);
                            if (read > 0) {
                                error += ":" + new JSONObject(new String(reply, 0, read, "UTF-8")).optString("error");
                            }
                        } catch (Exception ignored) {
                        }
                    }
                    finish(done, code == 200, error);
                } catch (Exception error) {
                    Log.e("Glitch", "send " + path, error);
                    finish(done, false, "network");
                } finally {
                    if (connection != null) {
                        connection.disconnect();
                    }
                }
            }
        });
    }

    private static void finish(final Done done, final boolean ok, final String error) {
        if (done == null) {
            return;
        }
        main.post(new Runnable() {
            @Override
            public void run() {
                done.run(ok, error);
            }
        });
    }

    private GlitchClient() {
    }
}
