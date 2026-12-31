package ar.eze.glitch;

import android.app.KeyguardManager;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.URL;

public class KioskService extends Service {
    private PowerManager.WakeLock wakeLock;
    private KeyguardManager.KeyguardLock keyguardLock;
    private GlitchHost host;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private PetNotifications notifications;
    private String cueStream;
    private long lastCueId;
    private final Runnable dropKeyguard = new Runnable() {
        @Override
        public void run() {
            if (keyguardLock != null) {
                keyguardLock.disableKeyguard();
            }
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "glitch:kiosk");
        wakeLock.setReferenceCounted(false);
        wakeLock.acquire();
        KeyguardManager keyguard = (KeyguardManager) getSystemService(KEYGUARD_SERVICE);
        keyguardLock = keyguard.newKeyguardLock("glitch");
        dropKeyguard.run();
        handler.postDelayed(dropKeyguard, 3000);
        handler.postDelayed(dropKeyguard, 12000);
        handler.postDelayed(dropKeyguard, 25000);
        registerReceiver(new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                dropKeyguard.run();
            }
        }, new IntentFilter(Intent.ACTION_SCREEN_ON));
        host = new GlitchHost(this);
        GlitchClient.init(host);
        notifications = new PetNotifications(this);
        discover();
        watchState();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void discover() {
        new Thread(new Runnable() {
            @Override
            public void run() {
                while (true) {
                    askPc();
                    SystemClock.sleep(10000);
                }
            }
        }, "glitch-discover").start();
    }

    private void watchState() {
        new Thread(new Runnable() {
            private int misses;

            @Override
            public void run() {
                while (true) {
                    if (pull()) {
                        misses = 0;
                    } else {
                        misses += 1;
                        if (misses > 2) {
                            PetModel.offline();
                        }
                    }
                    SystemClock.sleep(700);
                }
            }
        }, "glitch-state").start();
    }

    private boolean pull() {
        if (host.tryCable()) {
            boolean answered = pull(GlitchHost.CABLE);
            host.cableAnswered(answered);
            if (answered) {
                return true;
            }
        }
        String wifi = host.wifi();
        return wifi != null && pull(wifi);
    }

    private boolean pull(String base) {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(base + "/state").openConnection();
            connection.setConnectTimeout(800);
            connection.setReadTimeout(800);
            connection.setUseCaches(false);
            String key = host.key();
            if (key.length() > 0) {
                connection.setRequestProperty("X-Glitch-Key", key);
            }
            if (connection.getResponseCode() != 200) {
                return false;
            }
            JSONObject json = new JSONObject(read(connection.getInputStream()));
            String previousState = PetModel.get().state;
            String state = json.optString("state", "idle");
            PetModel.publish(
                    state,
                    json.optString("battery", "unknown"),
                    json.optString("title", ""),
                    json.optString("detail", ""),
                    rings(json.optJSONArray("windows")),
                    json.optString("quota_app", ""),
                    json.optString("quota_agent", ""),
                    quotas(json.optJSONArray("quotas")));
            PetModel.publishCards(cards(json), json.optBoolean("away", false));
            publishApps(json.optJSONArray("apps"));
            publishChats(json.optJSONArray("chats"));
            final boolean hasCards = PetModel.topCard() != null;
            handler.post(new Runnable() {
                @Override
                public void run() {
                    notifications.onCards(hasCards);
                }
            });
            dispatchCues(json, state, previousState);
            return true;
        } catch (Exception error) {
            return false;
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    /** Only a tablet with the key gets the list; without it the menu keeps the last one.
     * An icon already downloaded is kept while its version is the same. */
    private void publishApps(JSONArray list) {
        if (list == null) {
            return;
        }
        java.util.HashMap<String, PetModel.App> before = new java.util.HashMap<>();
        for (PetModel.App app : PetModel.apps()) {
            before.put(app.id, app);
        }
        java.util.ArrayList<PetModel.App> found = new java.util.ArrayList<>();
        for (int i = 0; i < list.length(); i++) {
            JSONObject item = list.optJSONObject(i);
            if (item == null || item.optString("id").length() == 0) {
                continue;
            }
            PetModel.App app = new PetModel.App(
                    item.optString("id"), item.optString("label", item.optString("id")), item.optString("icon", ""));
            PetModel.App old = before.get(app.id);
            if (old != null && old.icon.equals(app.icon)) {
                app.bitmap = old.bitmap;
            }
            found.add(app);
        }
        PetModel.publishApps(found.toArray(new PetModel.App[0]));
        fetchOneIcon();
    }

    /** The chats the PC lists, most urgent first. Only a tablet with the key gets them. */
    private void publishChats(JSONArray list) {
        if (list == null) {
            return;
        }
        // The PC says how many seconds ago; kept as a moment so the text keeps ageing.
        long now = SystemClock.uptimeMillis() / 1000;
        java.util.ArrayList<PetModel.Chat> found = new java.util.ArrayList<>();
        for (int i = 0; i < list.length(); i++) {
            JSONObject item = list.optJSONObject(i);
            if (item == null || item.optString("id").length() == 0) {
                continue;
            }
            JSONArray children = item.optJSONArray("children");
            java.util.ArrayList<PetModel.Run> runs = new java.util.ArrayList<>();
            for (int j = 0; children != null && j < children.length(); j++) {
                JSONObject child = children.optJSONObject(j);
                if (child != null) {
                    runs.add(new PetModel.Run(child.optString("agent", ""), child.optString("title", ""),
                            child.optString("state", "work"), now - child.optLong("ago", 0)));
                }
            }
            found.add(new PetModel.Chat(item.optString("id"), item.optString("agent", ""),
                    item.optString("title", ""), item.optString("project", ""),
                    item.optString("state", "idle"), item.optString("app", ""),
                    now - item.optLong("ago", 0), runs.toArray(new PetModel.Run[0])));
        }
        PetModel.publishChats(found.toArray(new PetModel.Chat[0]));
    }

    // When an icon failed, it is tried again a while later, not on every poll.
    private final java.util.HashMap<String, Long> iconFailed = new java.util.HashMap<>();

    /** One icon per poll, so the state keeps coming while the icons load. */
    private void fetchOneIcon() {
        long now = SystemClock.uptimeMillis();
        for (PetModel.App app : PetModel.apps()) {
            if (app.bitmap != null || app.icon.length() == 0) {
                continue;
            }
            Long failed = iconFailed.get(app.id + "@" + app.icon);
            if (failed != null && now - failed < 60000) {
                continue;
            }
            app.bitmap = downloadIcon(app.id);
            if (app.bitmap == null) {
                iconFailed.put(app.id + "@" + app.icon, now);
            }
            return;
        }
    }

    private android.graphics.Bitmap downloadIcon(String id) {
        String base = host.base();
        String key = host.key();
        if (base == null || key.length() == 0) {
            return null;
        }
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(base + "/icon/" + id).openConnection();
            connection.setConnectTimeout(800);
            connection.setReadTimeout(1500);
            connection.setUseCaches(false);
            connection.setRequestProperty("X-Glitch-Key", key);
            if (connection.getResponseCode() != 200) {
                return null;
            }
            InputStream stream = connection.getInputStream();
            try {
                return android.graphics.BitmapFactory.decodeStream(stream);
            } finally {
                stream.close();
            }
        } catch (Exception error) {
            Log.e("Glitch", "icon " + id, error);
            return null;
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private PetModel.Card[] cards(JSONObject json) {
        JSONArray raw = json.optJSONArray("cards");
        if (raw == null) {
            return new PetModel.Card[0];
        }
        java.util.ArrayList<PetModel.Card> result = new java.util.ArrayList<>();
        for (int i = 0; i < raw.length(); i++) {
            JSONObject item = raw.optJSONObject(i);
            if (item == null || item.optString("id").length() == 0) {
                continue;
            }
            JSONArray rawQuestions = item.optJSONArray("questions");
            int count = rawQuestions == null ? 0 : rawQuestions.length();
            PetModel.Question[] questions = new PetModel.Question[count];
            boolean valid = true;
            for (int q = 0; q < count; q++) {
                JSONObject question = rawQuestions.optJSONObject(q);
                JSONArray options = question == null ? null : question.optJSONArray("options");
                if (options == null || options.length() == 0) {
                    valid = false;
                    break;
                }
                String[] labels = new String[options.length()];
                for (int o = 0; o < labels.length; o++) {
                    labels[o] = options.optString(o);
                }
                questions[q] = new PetModel.Question(question.optString("question"),
                        question.optString("header"), labels, question.optBoolean("multi"));
            }
            String kind = item.optString("kind", "attention");
            if ("question".equals(kind) && (!valid || count == 0)) {
                kind = "attention";
            }
            result.add(new PetModel.Card(item.optString("id"), kind, item.optString("title"),
                    item.optString("tool"), item.optString("detail"), valid ? questions : null));
        }
        return result.toArray(new PetModel.Card[0]);
    }

    /** The other agents' quotas the PC lists, the most recent first. */
    private PetModel.Quota[] quotas(JSONArray list) {
        if (list == null) {
            return new PetModel.Quota[0];
        }
        java.util.ArrayList<PetModel.Quota> found = new java.util.ArrayList<>();
        for (int i = 0; i < list.length(); i++) {
            JSONObject item = list.optJSONObject(i);
            if (item != null) {
                PetModel.Ring[] rings = rings(item.optJSONArray("windows"));
                if (rings.length > 0) {
                    found.add(new PetModel.Quota(item.optString("app", ""), item.optString("agent", ""), rings));
                }
            }
        }
        return found.toArray(new PetModel.Quota[0]);
    }

    private PetModel.Ring[] rings(JSONArray raw) {
        if (raw == null) {
            return new PetModel.Ring[0];
        }
        PetModel.Ring[] rings = new PetModel.Ring[raw.length()];
        for (int i = 0; i < rings.length; i++) {
            JSONObject item = raw.optJSONObject(i);
            int used = 0;
            String label = "";
            if (item != null) {
                used = (int) Math.round(item.optDouble("used", 0));
                if (used < 0) {
                    used = 0;
                } else if (used > 100) {
                    used = 100;
                }
                label = item.optString("label", "");
            }
            rings[i] = new PetModel.Ring(used, label);
        }
        return rings;
    }

    private void dispatchCues(JSONObject json, String state, String previousState) {
        String stream = json.optString("cue_stream", "");
        boolean firstPoll = cueStream == null;
        boolean pendingAtStartup = firstPoll && "attention".equals(state);
        if ((stream.isEmpty() || pendingAtStartup) && !state.equals(previousState)) {
            postCue(state, "");
        }
        if (stream.isEmpty()) {
            return;
        }
        if (!stream.equals(cueStream)) {
            cueStream = stream;
            lastCueId = 0;
        }
        JSONArray cues = json.optJSONArray("cues");
        if (cues == null) {
            return;
        }
        // The first poll establishes a baseline. Later polls can repeat recent cues.
        for (int i = 0; i < cues.length(); i++) {
            JSONObject cue = cues.optJSONObject(i);
            long id = cue == null ? 0 : cue.optLong("id", 0);
            if (id <= lastCueId) {
                continue;
            }
            lastCueId = id;
            if (!firstPoll) {
                postCue(cue.optString("type"), cue.optString("label"));
            }
        }
    }

    private void postCue(final String type, final String label) {
        handler.post(new Runnable() {
            @Override
            public void run() {
                notifications.onCue(type, label);
            }
        });
    }

    private String read(InputStream stream) throws Exception {
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        byte[] chunk = new byte[1024];
        int total = 0;
        int count;
        while ((count = stream.read(chunk)) >= 0 && total < 65536) {
            buffer.write(chunk, 0, count);
            total += count;
        }
        stream.close();
        return buffer.toString("UTF-8");
    }

    private void askPc() {
        DatagramSocket socket = null;
        try {
            socket = new DatagramSocket();
            socket.setBroadcast(true);
            socket.setSoTimeout(1500);
            byte[] payload = "glitch?".getBytes("US-ASCII");
            socket.send(new DatagramPacket(payload, payload.length, InetAddress.getByName("255.255.255.255"), 4748));
            byte[] buffer = new byte[32];
            DatagramPacket reply = new DatagramPacket(buffer, buffer.length);
            socket.receive(reply);
            String text = new String(reply.getData(), 0, reply.getLength(), "US-ASCII").trim();
            if ("glitch".equals(text)) {
                host.discover(reply.getAddress().getHostAddress());
            }
        } catch (Exception ignored) {
        } finally {
            if (socket != null) {
                socket.close();
            }
        }
    }
}
