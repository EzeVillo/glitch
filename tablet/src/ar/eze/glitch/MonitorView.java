package ar.eze.glitch;

import android.content.Context;
import android.media.MediaCodec;
import android.media.MediaFormat;
import android.os.SystemClock;
import android.util.Log;
import android.view.MotionEvent;
import android.view.Surface;
import android.view.SurfaceHolder;
import android.view.SurfaceView;

import java.io.BufferedReader;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.FileReader;
import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.util.concurrent.LinkedBlockingQueue;

/** Shows the PC's video. It only connects to the USB tunnel, never to the network. */
final class MonitorView extends SurfaceView implements SurfaceHolder.Callback {
    private static final int PORT = 4750;
    private static final int WIDTH = 1280;
    private static final int HEIGHT = 800;
    // How the PC tells the fingers from the number of a frame shown.
    private static final int TOUCH = 0x80000000;
    private static final int CANCEL = 0x40000000;
    private static final int RECEIVED = 0x10000000;
    private static final int CHUNK = 8192;
    private static final int LEAVE_FINGERS = 3;
    private static final long LEAVE_MS = 1000;
    private static final int MAX_PACKET = 4 * 1024 * 1024;

    // With the cable the tablet is a monitor by itself, unless it was turned off by hand. That
    // lasts until the cable or the PC goes away.
    private boolean dismissed;
    private boolean automatic;
    private long lookedAt;
    private boolean cable;
    private volatile boolean wanted;
    private volatile long shownAt;
    private volatile boolean reached;
    private volatile boolean dropped;
    private volatile long wantedAt;
    private Link link;
    // Three fingers: not for the PC, but to turn the monitor off if they stay.
    private boolean leaving;
    private final Runnable leave = new Runnable() {
        @Override
        public void run() {
            turn(false);
        }
    };

    MonitorView(Context context) {
        super(context);
        getHolder().addCallback(this);
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        int action = event.getActionMasked();
        if (action == MotionEvent.ACTION_DOWN) {
            leaving = false;
        }
        int lifted = action == MotionEvent.ACTION_POINTER_UP ? event.getActionIndex() : -1;
        int down = action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL
                ? 0 : event.getPointerCount() - (lifted < 0 ? 0 : 1);
        if (down >= LEAVE_FINGERS && !leaving) {
            leaving = true;
            send(new int[]{TOUCH | CANCEL});
            postDelayed(leave, LEAVE_MS);
        }
        if (leaving) {
            if (down < LEAVE_FINGERS) {
                removeCallbacks(leave);
            }
            return true;
        }
        if (action == MotionEvent.ACTION_CANCEL) {
            send(new int[]{TOUCH | CANCEL});
            return true;
        }
        int[] message = new int[1 + down];
        message[0] = TOUCH | down;
        int at = 1;
        for (int i = 0; i < event.getPointerCount() && at < message.length; i++) {
            if (i != lifted) {
                message[at++] = (event.getPointerId(i) & 0xF) << 24
                        | scaled(event.getX(i), getWidth(), WIDTH) << 12
                        | scaled(event.getY(i), getHeight(), HEIGHT);
            }
        }
        send(message);
        return true;
    }

    private static int scaled(float value, int size, int target) {
        int result = size <= 0 ? 0 : (int) (value * target / size);
        return Math.max(0, Math.min(target - 1, result));
    }

    private void send(int[] message) {
        Link current = link;
        if (current != null) {
            current.touches.offer(message);
        }
    }

    /** By hand: the button, or three fingers. */
    void turn(boolean on) {
        dismissed = !on;
        automatic = false;
        setWanted(on);
    }

    /** Turns it on when the cable is connected. Called often from the screen's thread. */
    void follow() {
        long now = SystemClock.uptimeMillis();
        if (now - lookedAt < 1000) {
            return;
        }
        lookedAt = now;
        cable = tunnel();
        if (!cable) {
            dismissed = false;
            if (automatic && wanted && !reached) {
                setWanted(false);
            }
        } else if (!dismissed && !wanted) {
            automatic = true;
            setWanted(true);
        }
    }

    /** Whether adb listens here for the PC, that is, the cable is connected and Glitch is on. */
    private static boolean tunnel() {
        String listening = String.format(":%04X 00000000:0000 0A", PORT);
        try (BufferedReader sockets = new BufferedReader(new FileReader("/proc/net/tcp"))) {
            String line;
            while ((line = sockets.readLine()) != null) {
                if (line.contains(listening)) {
                    return true;
                }
            }
        } catch (IOException ignored) {
        }
        return false;
    }

    void setWanted(boolean value) {
        wanted = value;
        reached = false;
        dropped = false;
        wantedAt = SystemClock.uptimeMillis();
        restart();
    }

    boolean wanted() {
        return wanted;
    }

    /** Whether it can be turned on: through Wi-Fi there is no monitor. */
    boolean available() {
        return cable;
    }

    /** Whether the picture is arriving. If not, the pet takes the screen back. */
    boolean live() {
        return wanted && shownAt != 0 && SystemClock.uptimeMillis() - shownAt < 1500;
    }

    /** Why it stopped, or never started, or null. */
    String ended() {
        if (dropped) {
            return "Se desconectó el monitor";
        }
        if (wanted && !automatic && !reached && SystemClock.uptimeMillis() - wantedAt > 6000) {
            return "El monitor necesita el cable USB";
        }
        return null;
    }

    private synchronized void restart() {
        if (link != null) {
            link.finish();
            link = null;
        }
        shownAt = 0;
        Surface surface = getHolder().getSurface();
        if (wanted && surface != null && surface.isValid()) {
            link = new Link(surface);
            link.start();
        }
    }

    @Override
    public void surfaceCreated(SurfaceHolder holder) {
        restart();
    }

    @Override
    public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
    }

    @Override
    public synchronized void surfaceDestroyed(SurfaceHolder holder) {
        if (link != null) {
            link.finish();
            link = null;
        }
    }

    /** Tells the PC each time CHUNK more bytes arrived: it does not send more until then. */
    private static final class Counted extends FilterInputStream {
        private final DataOutputStream out;
        private int count;

        Counted(InputStream in, DataOutputStream out) {
            super(in);
            this.out = out;
        }

        @Override
        public int read() throws IOException {
            int value = super.read();
            add(value < 0 ? 0 : 1);
            return value;
        }

        @Override
        public int read(byte[] buffer, int offset, int length) throws IOException {
            int read = super.read(buffer, offset, length);
            add(Math.max(0, read));
            return read;
        }

        private void add(int bytes) throws IOException {
            count += bytes;
            while (count >= CHUNK) {
                count -= CHUNK;
                synchronized (out) {
                    out.writeInt(TOUCH | RECEIVED);
                }
            }
        }
    }

    private static final class Packet {
        final byte[] data;
        final int number;
        final boolean config;

        Packet(byte[] data, int number, boolean config) {
            this.data = data;
            this.number = number;
            this.config = config;
        }
    }

    private final class Link extends Thread {
        private final Surface surface;
        private volatile boolean running = true;
        private volatile Socket socket;
        final LinkedBlockingQueue<int[]> touches = new LinkedBlockingQueue<>();

        Link(Surface surface) {
            super("glitch-monitor");
            this.surface = surface;
        }

        /** Waits for the decoder to let go of the surface before it disappears. */
        void finish() {
            running = false;
            close();
            interrupt();
            try {
                join(2000);
            } catch (InterruptedException ignored) {
            }
        }

        private void close() {
            Socket current = socket;
            if (current != null) {
                try {
                    current.close();
                } catch (Exception ignored) {
                }
            }
        }

        @Override
        public void run() {
            while (running) {
                try {
                    play();
                } catch (Exception error) {
                    if (running) {
                        Log.w("Glitch", "monitor: " + error);
                    }
                }
                close();
                if (running && reached) {
                    // follow() turns it on again, if the cable is there.
                    dropped = true;
                    return;
                }
                if (running) {
                    try {
                        sleep(1000);
                    } catch (InterruptedException ignored) {
                    }
                }
            }
        }

        private void play() throws Exception {
            String key = GlitchClient.key();
            if (key.length() == 0) {
                return;
            }
            Socket current = new Socket();
            socket = current;
            current.connect(new InetSocketAddress("127.0.0.1", PORT), 1500);
            current.setTcpNoDelay(true);
            // The first picture waits for Windows to add the monitor.
            current.setSoTimeout(8000);
            final DataOutputStream out = new DataOutputStream(current.getOutputStream());
            out.write(("glitch-monitor " + key + "\n").getBytes("UTF-8"));
            DataInputStream in = new DataInputStream(new Counted(current.getInputStream(), out));

            final MediaCodec codec = MediaCodec.createDecoderByType("video/avc");
            final boolean[] decoding = {true};
            Thread drain = null;
            Thread fingers = null;
            Thread feed = null;
            // Apart, so that reading never waits for the decoder.
            final LinkedBlockingQueue<Packet> packets = new LinkedBlockingQueue<>();
            try {
                codec.configure(MediaFormat.createVideoFormat("video/avc", WIDTH, HEIGHT), surface, null, 0);
                codec.start();
                drain = new Thread("glitch-monitor-show") {
                    @Override
                    public void run() {
                        show(codec, out, decoding);
                    }
                };
                drain.start();
                touches.clear();
                fingers = new Thread("glitch-monitor-touch") {
                    @Override
                    public void run() {
                        sendTouches(out);
                    }
                };
                fingers.start();
                feed = new Thread("glitch-monitor-decode") {
                    @Override
                    public void run() {
                        decode(codec, packets, decoding);
                    }
                };
                feed.start();
                while (running) {
                    int length = in.readInt();
                    int number = in.readInt();
                    reached = true;
                    current.setSoTimeout(3000);
                    boolean config = in.readByte() != 0;
                    // Filler the PC adds so that adb never hangs (see PIECE in monitor.py).
                    byte[] padding = new byte[in.readUnsignedShort()];
                    if (length < 0 || length > MAX_PACKET) {
                        throw new IllegalStateException("bad packet");
                    }
                    byte[] data = new byte[length];
                    in.readFully(data);
                    in.readFully(padding);
                    // Empty: the PC has no picture now (locked), but it is still there.
                    if (length > 0) {
                        packets.offer(new Packet(data, number, config));
                    }
                }
            } finally {
                decoding[0] = false;
                close();
                if (fingers != null) {
                    fingers.interrupt();
                }
                stop(feed);
                stop(drain);
                codec.release();
            }
        }

        private void stop(Thread thread) {
            if (thread == null) {
                return;
            }
            thread.interrupt();
            boolean stopped = false;
            while (!stopped) {
                try {
                    thread.join(1000);
                    stopped = true;
                } catch (InterruptedException ignored) {
                }
            }
        }

        private void decode(MediaCodec codec, LinkedBlockingQueue<Packet> packets, boolean[] decoding) {
            try {
                while (running && decoding[0]) {
                    Packet packet = packets.take();
                    int slot = -1;
                    while (running && decoding[0] && slot < 0) {
                        slot = codec.dequeueInputBuffer(50000);
                    }
                    if (slot < 0) {
                        return;
                    }
                    ByteBuffer buffer = codec.getInputBuffer(slot);
                    buffer.clear();
                    buffer.put(packet.data);
                    // The time only carries the frame number, to tell the PC which one was shown.
                    codec.queueInputBuffer(slot, 0, packet.data.length, packet.number * 1000L,
                            packet.config ? MediaCodec.BUFFER_FLAG_CODEC_CONFIG : 0);
                }
            } catch (Exception error) {
                close();
            }
        }

        /** Off the screen's thread, where Android does not allow the network. */
        private void sendTouches(DataOutputStream out) {
            try {
                while (running) {
                    int[] message = touches.take();
                    ByteBuffer bytes = ByteBuffer.allocate(4 * message.length);
                    for (int value : message) {
                        bytes.putInt(value);
                    }
                    synchronized (out) {
                        out.write(bytes.array());
                    }
                }
            } catch (Exception error) {
                close();
            }
        }

        private void show(MediaCodec codec, DataOutputStream out, boolean[] decoding) {
            MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
            try {
                while (running && decoding[0]) {
                    int slot = codec.dequeueOutputBuffer(info, 50000);
                    if (slot < 0) {
                        continue;
                    }
                    codec.releaseOutputBuffer(slot, true);
                    shownAt = SystemClock.uptimeMillis();
                    synchronized (out) {
                        out.writeInt((int) (info.presentationTimeUs / 1000L));
                    }
                }
            } catch (Exception error) {
                close();
            }
        }
    }
}
