package ar.eze.glitch;

import android.content.Context;
import android.content.res.AssetFileDescriptor;
import android.media.AudioAttributes;
import android.media.SoundPool;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;

import java.util.ArrayDeque;

/**
 * Queues completion banners and plays attention sounds as soon as they arrive.
 * A card waiting for an answer goes first: banners wait until no card is left, and
 * one on screen when a card arrives goes back to the front of the queue.
 */
final class PetNotifications {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Context context;
    private final SoundPool pool;
    private final ArrayDeque<PetModel.Notice> completions = new ArrayDeque<>();
    private int doneId;
    private int askId;
    private boolean doneReady;
    private boolean askReady;
    private int pendingAttention;
    private boolean playingAttention;
    private boolean cardsShown;
    private final Runnable finishNotice = new Runnable() {
        @Override
        public void run() {
            PetModel.showNotice(null);
            showNext();
        }
    };
    private final Runnable finishAttention = new Runnable() {
        @Override
        public void run() {
            playingAttention = false;
            playAttention();
        }
    };

    PetNotifications(Context context) {
        this.context = context.getApplicationContext();
        pool = new SoundPool.Builder()
                .setMaxStreams(2)
                .setAudioAttributes(new AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                        .build())
                .build();
        pool.setOnLoadCompleteListener(new SoundPool.OnLoadCompleteListener() {
            @Override
            public void onLoadComplete(SoundPool soundPool, int sampleId, int status) {
                if (status != 0) {
                    Log.e("Glitch", "sound " + sampleId + " " + status);
                }
                if (sampleId == doneId) {
                    doneReady = status == 0;
                    if (!doneReady) {
                        doneId = 0;
                    }
                    showNext();
                } else if (sampleId == askId) {
                    askReady = status == 0;
                    if (!askReady) {
                        askId = 0;
                    }
                    playAttention();
                }
            }
        });
        doneId = load(context, "done.wav");
        askId = load(context, "ask.wav");
    }

    void onCue(String type, String label) {
        if ("attention".equals(type)) {
            pendingAttention++;
            playAttention();
        } else if ("done".equals(type)) {
            completions.addLast(new PetModel.Notice(label.isEmpty() ? "Tarea finalizada" : label));
            showNext();
        }
    }

    void onCards(boolean present) {
        if (present == cardsShown) {
            return;
        }
        cardsShown = present;
        if (present) {
            PetModel.Notice shown = PetModel.getNotice();
            if (shown != null) {
                handler.removeCallbacks(finishNotice);
                PetModel.showNotice(null);
                completions.addFirst(new PetModel.Notice(shown.label));
            }
        } else {
            showNext();
        }
    }

    private void playAttention() {
        if (pendingAttention == 0 || playingAttention || (askId != 0 && !askReady)) {
            return;
        }
        if (askId == 0) {
            pendingAttention = 0;
            Log.e("Glitch", "could not play cue attention");
            return;
        }
        pendingAttention--;
        playingAttention = true;
        playCue(askId, "attention");
        // Give each 260 ms cue time to finish when requests arrive together.
        handler.postDelayed(finishAttention, 310);
    }

    private void showNext() {
        if (completions.isEmpty() || cardsShown || PetModel.getNotice() != null || (doneId != 0 && !doneReady)) {
            return;
        }
        PetModel.Notice notice = completions.removeFirst();
        notice.shownAt = SystemClock.uptimeMillis();
        PetModel.showNotice(notice);
        handler.postAtTime(finishNotice, notice.shownAt + PetModel.Notice.DURATION_MS);
        playCue(doneId, "done");
    }

    private void playCue(int id, String type) {
        if (Quiet.muted(context)) {
            Log.i("Glitch", "cue " + type + " muted");
            return;
        }
        if (id == 0 || pool.play(id, 1f, 1f, 1, 0, 1f) == 0) {
            Log.e("Glitch", "could not play cue " + type);
        } else {
            Log.i("Glitch", "cue " + type);
        }
    }

    private int load(Context context, String name) {
        AssetFileDescriptor descriptor = null;
        try {
            descriptor = context.getAssets().openFd(name);
            return pool.load(descriptor, 1);
        } catch (Exception error) {
            Log.e("Glitch", name, error);
            return 0;
        } finally {
            if (descriptor != null) {
                try {
                    descriptor.close();
                } catch (Exception ignored) {
                }
            }
        }
    }
}
