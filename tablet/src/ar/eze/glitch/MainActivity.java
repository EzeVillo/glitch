package ar.eze.glitch;

import android.app.Activity;
import android.content.Intent;
import android.media.AudioManager;
import android.os.Bundle;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.FrameLayout;

public class MainActivity extends Activity {
    private PetView pet;
    private MonitorView monitor;
    private final Runnable chooseScreen = new Runnable() {
        @Override
        public void run() {
            String ended = monitor.ended();
            if (ended != null) {
                monitor.setWanted(false);
                PetModel.flash(ended);
            }
            monitor.follow();
            // As a monitor the tablet shows nothing else; Glitch only makes its sounds.
            int wanted = monitor.live() ? View.INVISIBLE : View.VISIBLE;
            if (pet.getVisibility() != wanted) {
                pet.setVisibility(wanted);
            }
            pet.postDelayed(this, 100);
        }
    };
    // A volume key that answered a card: its release must not change the volume either.
    private int answeredKey = -1;
    private static final int IMMERSIVE = View.SYSTEM_UI_FLAG_FULLSCREEN
            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
            | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
            | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setVolumeControlStream(AudioManager.STREAM_MUSIC);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
                | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
                | WindowManager.LayoutParams.FLAG_DISMISS_KEYGUARD
                | WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED);
        pet = new PetView(this);
        monitor = new MonitorView(this);
        pet.cards().setMonitor(monitor);
        FrameLayout screen = new FrameLayout(this);
        screen.addView(monitor);
        screen.addView(pet);
        setContentView(screen);
        pet.post(chooseScreen);
        startService(new Intent(this, KioskService.class));
        readMonitor(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        readMonitor(intent);
    }

    @Override
    protected void onDestroy() {
        pet.removeCallbacks(chooseScreen);
        super.onDestroy();
    }

    private void readMonitor(Intent intent) {
        if (intent != null && intent.hasExtra("monitor")) {
            monitor.turn(intent.getBooleanExtra("monitor", false));
        }
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        int code = event.getKeyCode();
        if (pet != null && (code == KeyEvent.KEYCODE_VOLUME_UP || code == KeyEvent.KEYCODE_VOLUME_DOWN)) {
            if (event.getAction() == KeyEvent.ACTION_DOWN) {
                if (answeredKey == code) {
                    return true;
                }
                // Over the video there is no card to see, so the keys only change the volume.
                if (event.getRepeatCount() == 0 && pet.getVisibility() == View.VISIBLE
                        && pet.cards().volume(code == KeyEvent.KEYCODE_VOLUME_UP)) {
                    answeredKey = code;
                    return true;
                }
            } else if (event.getAction() == KeyEvent.ACTION_UP && answeredKey == code) {
                answeredKey = -1;
                return true;
            }
        }
        return super.dispatchKeyEvent(event);
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            getWindow().getDecorView().setSystemUiVisibility(IMMERSIVE);
        }
    }
}
