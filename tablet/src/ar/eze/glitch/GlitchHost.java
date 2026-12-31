package ar.eze.glitch;

import android.content.Context;
import android.os.SystemClock;
import android.util.Log;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileReader;

/** Where the PC is: through the USB cable while it answers there, or through Wi-Fi. */
final class GlitchHost {
    /** adb listens here for the PC while the cable is connected. */
    static final String CABLE = "http://127.0.0.1:4751";
    private static final long CABLE_RETRY_MS = 2000;

    private final Context context;
    private volatile boolean cable;
    private volatile long cableTriedAt;
    private volatile String discovered = "";
    private long fileReadAt;
    private String fileHost = "";
    private long keyReadAt;
    private String key = "";

    GlitchHost(Context context) {
        this.context = context.getApplicationContext();
    }

    /** The address for anything but the state, whose polls find out which one works. An order
     * is never repeated through the other one: the PC could obey it twice. Null if unknown. */
    String base() {
        return cable ? CABLE : wifi();
    }

    String wifi() {
        String ip = current();
        return valid(ip) ? "http://" + ip + ":4747" : null;
    }

    /** Whether to ask for the state through the cable: always while it works, and if not, every
     * now and then. The PC does not talk there without the key. */
    boolean tryCable() {
        return key().length() > 0
                && (cable || SystemClock.uptimeMillis() - cableTriedAt >= CABLE_RETRY_MS);
    }

    void cableAnswered(boolean answered) {
        cableTriedAt = SystemClock.uptimeMillis();
        if (cable != answered) {
            cable = answered;
            Log.i("Glitch", answered ? "through the cable" : "through Wi-Fi");
        }
    }

    private String current() {
        if (discovered.length() > 0) {
            return discovered;
        }
        long now = SystemClock.uptimeMillis();
        if (now - fileReadAt > 5000) {
            fileHost = readFile();
            fileReadAt = now;
        }
        if (fileHost.length() > 0) {
            return fileHost;
        }
        return context.getSharedPreferences("glitch", Context.MODE_PRIVATE).getString("host", "");
    }

    /** The PC's .glitch-key, pushed to /sdcard/glitch-key.txt. Without it there are no cards. */
    synchronized String key() {
        long now = SystemClock.uptimeMillis();
        if (keyReadAt == 0 || now - keyReadAt > 10000) {
            String line = firstLine("/sdcard/glitch-key.txt");
            key = line.matches("[A-Za-z0-9_\\-]{16,128}") ? line : "";
            keyReadAt = now;
        }
        return key;
    }

    void discover(String ip) {
        if (!valid(ip)) {
            return;
        }
        discovered = ip;
        context.getSharedPreferences("glitch", Context.MODE_PRIVATE).edit().putString("host", ip).apply();
    }

    private String readFile() {
        String line = firstLine("/sdcard/glitch-host.txt");
        return valid(line) ? line : "";
    }

    private static String firstLine(String path) {
        BufferedReader reader = null;
        try {
            reader = new BufferedReader(new FileReader(new File(path)));
            String line = reader.readLine();
            if (line == null) {
                return "";
            }
            return line.replace("\uFEFF", "").trim();
        } catch (Exception ignored) {
            return "";
        } finally {
            if (reader != null) {
                try {
                    reader.close();
                } catch (Exception ignored) {
                }
            }
        }
    }

    static boolean valid(String ip) {
        if (ip == null || ip.length() == 0 || "0.0.0.0".equals(ip)) {
            return false;
        }
        String[] parts = ip.split("\\.");
        if (parts.length != 4) {
            return false;
        }
        for (int i = 0; i < 4; i++) {
            if (parts[i].length() == 0 || parts[i].length() > 3) {
                return false;
            }
            for (int c = 0; c < parts[i].length(); c++) {
                if (parts[i].charAt(c) < '0' || parts[i].charAt(c) > '9') {
                    return false;
                }
            }
            int value = Integer.parseInt(parts[i]);
            if (value > 255) {
                return false;
            }
        }
        return true;
    }
}
