package ar.eze.glitch;

import android.content.Context;

/**
 * Silent mode: the cues are not played, everything else still shows. It stays on,
 * across restarts, until it is turned off from the tablet.
 */
final class Quiet {
    private static final String KEY = "muted";
    private static volatile boolean muted;
    private static volatile boolean loaded;

    private Quiet() {
    }

    static boolean muted(Context context) {
        if (!loaded) {
            muted = context.getSharedPreferences("glitch", Context.MODE_PRIVATE).getBoolean(KEY, false);
            loaded = true;
        }
        return muted;
    }

    static void set(Context context, boolean on) {
        muted = on;
        loaded = true;
        context.getSharedPreferences("glitch", Context.MODE_PRIVATE).edit().putBoolean(KEY, on).apply();
    }
}
