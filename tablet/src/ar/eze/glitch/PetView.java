package ar.eze.glitch;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PorterDuff;
import android.graphics.PorterDuffXfermode;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.Typeface;
import android.os.SystemClock;
import android.text.TextPaint;
import android.text.TextUtils;
import android.util.Log;
import android.view.MotionEvent;
import android.view.View;

/** The same 768×512 picture the page draws, without a browser. */
final class PetView extends View {
    private static final float W = 768f;
    private static final float H = 512f;
    private static final float TAU = (float) (Math.PI * 2);
    private static final int CREAM = 0xfffff0d6;
    private static final int VIOLET = 0xffd6baff;
    private static final int CORAL = 0xffff9c95;
    private static final int GREEN = 0xff8ce9a9;
    private static final int CHECK_GREEN = 0xff8ce9a9;
    private static final int INK = 0xff101017;
    private static final float BANNER_HEIGHT = 38f;
    private static final float BANNER_SIDE_MARGIN = 104f;
    private static final float BANNER_INSETS = 48f;

    private static final String[] CUBE_FILES = {
            "cube-coral.png", "cube-top.png", "cube-right.png", "cube-left.png",
            "cube-leftlow.png", "cube-bottom.png", "cube-rightlow.png"
    };
    private static final float[] CUBE_X = {439, 388, 476, 197, 210, 263, 442};
    private static final float[] CUBE_Y = {28, 68, 104, 141, 310, 353, 376};

    private final Bitmap base;
    private final Bitmap patch;
    private final Bitmap work;
    private final Bitmap[] cubes = new Bitmap[CUBE_FILES.length];
    private final Bitmap frame;
    private final Canvas paper;
    private final Paint bitmapPaint = new Paint(Paint.FILTER_BITMAP_FLAG | Paint.ANTI_ALIAS_FLAG);
    private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint stroke = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path path = new Path();
    private final Path body = new Path();
    private final RectF dest = new RectF();
    private final RectF banner = new RectF();
    private final Paint bannerPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint bannerText = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final PorterDuffXfermode screen = new PorterDuffXfermode(PorterDuff.Mode.SCREEN);

    private String shownState = "";
    private String shownBattery = "";
    private long motionStart;
    private long transitionAt;
    private float fromOpen = 1f;
    private float open = 1f;
    private float fromFocus;
    private float focus;
    private PetModel.Notice shownNotice;
    private float noticeTextLimit;
    private CharSequence noticeText;
    private final CardLayer cards = new CardLayer(this);

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            invalidate();
            postDelayed(this, 32);
        }
    };

    PetView(Context context) {
        super(context);
        setBackgroundColor(INK);
        base = load("base.jpg");
        patch = load("patch.png");
        work = load("work.jpg");
        for (int i = 0; i < CUBE_FILES.length; i++) {
            cubes[i] = load(CUBE_FILES[i]);
        }
        frame = Bitmap.createBitmap((int) W, (int) H, Bitmap.Config.ARGB_8888);
        paper = new Canvas(frame);
        buildBody();
        stroke.setStyle(Paint.Style.STROKE);
        stroke.setStrokeCap(Paint.Cap.ROUND);
        stroke.setStrokeJoin(Paint.Join.ROUND);
        bannerText.setTextSize(16f);
        bannerText.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        bannerPaint.setStrokeCap(Paint.Cap.ROUND);
        long now = SystemClock.uptimeMillis();
        motionStart = now;
        transitionAt = now;
    }

    private Bitmap load(String name) {
        try {
            return BitmapFactory.decodeStream(getContext().getAssets().open(name));
        } catch (Exception error) {
            Log.e("Glitch", name, error);
            return null;
        }
    }

    @Override
    protected void onAttachedToWindow() {
        super.onAttachedToWindow();
        removeCallbacks(tick);
        post(tick);
    }

    @Override
    protected void onDetachedFromWindow() {
        removeCallbacks(tick);
        super.onDetachedFromWindow();
    }

    @Override
    protected void onDraw(Canvas canvas) {
        PetModel.Shot shot = PetModel.get();
        long now = SystemClock.uptimeMillis();
        if (!shot.state.equals(shownState) || !shot.battery.equals(shownBattery)) {
            fromOpen = open;
            fromFocus = focus;
            shownState = shot.state;
            shownBattery = shot.battery;
            motionStart = now;
            transitionAt = now;
        }
        float seconds = (now - motionStart) / 1000f;
        float target = eyeTarget(shot.state, shot.battery);
        open = fromOpen + (target - fromOpen) * ease((now - transitionAt) / 650f);
        if ("idle".equals(shot.state) && !"empty".equals(shot.battery) && seconds > 1f) {
            float blink = seconds % 4.7f;
            open *= 1f - 0.97f * Math.max(0f, 1f - Math.abs(blink - 3.8f) / 0.13f);
        }
        float focusTarget = "work".equals(shot.state) && !"empty".equals(shot.battery) ? 1f : 0f;
        focus = fromFocus + (focusTarget - fromFocus) * ease((now - transitionAt) / 650f);
        render(shot, seconds, open, focus);

        int width = getWidth();
        int height = getHeight();
        float scale = Math.max(width / W, height / H);
        float drawnW = W * scale;
        float drawnH = H * scale;
        float left = (width - drawnW) / 2f;
        float top = (height - drawnH) / 2f;
        canvas.drawColor(INK);
        dest.set(left, top, left + drawnW, top + drawnH);
        canvas.drawBitmap(frame, null, dest, bitmapPaint);
        drawNotice(canvas, now, width, Math.min(width / W, height / H));
        cards.draw(canvas, Math.min(width / W, height / H), width, height);
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        return cards.touch(event, Math.min(getWidth() / W, getHeight() / H));
    }

    CardLayer cards() {
        return cards;
    }

    private void drawNotice(Canvas canvas, long now, int width, float scale) {
        PetModel.Notice notice = PetModel.getNotice();
        if (notice == null) {
            return;
        }
        if (notice != shownNotice) {
            shownNotice = notice;
            noticeText = null;
            announceForAccessibility(notice.label);
        }
        float screenWidth = width / scale;
        float textLimit = Math.min(570f, screenWidth - 2f * BANNER_SIDE_MARGIN - BANNER_INSETS);
        if (noticeText == null || noticeTextLimit != textLimit) {
            noticeText = TextUtils.ellipsize(notice.label, bannerText, textLimit, TextUtils.TruncateAt.END);
            noticeTextLimit = textLimit;
        }
        long elapsed = now - notice.shownAt;
        float entrance = ease(elapsed / 240f);
        float exit = ease((PetModel.Notice.DURATION_MS - elapsed) / 300f);
        int alpha = Math.round(255f * Math.min(entrance, exit));
        float top = 13f - (1f - entrance) * (BANNER_HEIGHT + 13f) - (1f - exit) * 10f;
        float textWidth = bannerText.measureText(noticeText, 0, noticeText.length());
        float left = (screenWidth - textWidth - BANNER_INSETS) / 2f;
        banner.set(left, top, left + textWidth + BANNER_INSETS, top + BANNER_HEIGHT);

        canvas.save();
        canvas.scale(scale, scale);
        bannerPaint.setStyle(Paint.Style.FILL);
        bannerPaint.setColor(0xff20192d);
        bannerPaint.setAlpha(alpha);
        canvas.drawRoundRect(banner, 10f, 10f, bannerPaint);
        bannerPaint.setStyle(Paint.Style.STROKE);
        bannerPaint.setColor(VIOLET);
        bannerPaint.setAlpha(alpha / 2);
        bannerPaint.setStrokeWidth(0.85f);
        canvas.drawRoundRect(banner, 10f, 10f, bannerPaint);
        bannerPaint.setColor(CHECK_GREEN);
        bannerPaint.setAlpha(alpha);
        bannerPaint.setStrokeWidth(1.9f);
        canvas.drawLine(left + 14f, top + 19f, left + 18f, top + 23f, bannerPaint);
        canvas.drawLine(left + 18f, top + 23f, left + 25f, top + 15f, bannerPaint);
        bannerText.setColor(CREAM);
        bannerText.setAlpha(alpha);
        float baseline = top + (BANNER_HEIGHT - bannerText.ascent() - bannerText.descent()) / 2f;
        canvas.drawText(noticeText, 0, noticeText.length(), left + 35f, baseline, bannerText);
        canvas.restore();
    }

    private void render(PetModel.Shot shot, float seconds, float eyesOpen, float eyeFocus) {
        paper.drawColor(INK);
        float bob = 0f;
        float tilt = 0f;
        String state = shot.state;
        if ("idle".equals(state) || "background".equals(state)) {
            bob = 1.8f * (float) Math.sin(TAU * seconds / 4f);
        } else if ("attention".equals(state)) {
            tilt = 0.022f * ease(seconds / 0.35f);
        } else if ("done".equals(state) && seconds < 1f) {
            bob = -15f * (float) Math.sin(Math.PI * clamp(seconds / 0.95f));
        }
        paper.save();
        paper.translate(384f, 256f + bob);
        paper.rotate((float) Math.toDegrees(tilt));
        paper.scale(1.035f, 1.035f);
        paper.translate(-384f, -256f);
        boolean working = "work".equals(state) && !"empty".equals(shot.battery);
        if (working) {
            drawImage(work, 0, 0, W, H);
            float blend = ease(seconds / 0.45f);
            for (int i = 0; i < cubes.length; i++) {
                float angle = TAU * seconds / 2.9f + i * 0.78f;
                float dx = 9f * (float) Math.sin(angle) * blend;
                float dy = 6.5f * (float) Math.cos(angle) * blend;
                drawImage(cubes[i], CUBE_X[i] + dx, CUBE_Y[i] + dy, 0, 0);
            }
        } else {
            drawImage(base, 0, 0, W, H);
        }
        String expression = "done".equals(state) && eyesOpen > 0.8f ? "happy" : "normal";
        eyes(eyesOpen, expression, eyeFocus);
        paper.restore();

        if (working) {
            scan(seconds);
        }
        if ("attention".equals(state)) {
            mark(621f, 188f + 3f * (float) Math.sin(seconds * 2f), "?", 78f, CREAM, VIOLET, 14f);
        }
        if ("done".equals(state)) {
            check(seconds);
        }
        if ("offline".equals(state)) {
            zees(seconds);
        }
        if ("background".equals(state)) {
            dots(seconds);
        }
        if ("empty".equals(shot.battery)) {
            fill.setShader(null);
            fill.setXfermode(null);
            fill.setShadowLayer(0, 0, 0, 0);
            fill.setColor(0x1f110e1b);
            paper.drawRect(0, 0, W, H, fill);
        }
    }

    private void scan(float seconds) {
        paper.save();
        paper.translate(384f, 256f);
        paper.scale(1.035f, 1.035f);
        paper.translate(-384f, -256f);
        paper.clipPath(body);
        float y = 65f + (seconds / 2.65f % 1f) * 365f;
        fill.setShader(new LinearGradient(0, y - 28f, 0, y + 28f, new int[]{
                0x00c29eff, 0x21c29eff, 0x91d9c3ff, 0xd1f6e6ff, 0x3bc29eff, 0x00c29eff
        }, new float[]{0f, 0.37f, 0.49f, 0.53f, 0.62f, 1f}, Shader.TileMode.CLAMP));
        fill.setXfermode(screen);
        paper.drawRect(190f, y - 28f, 565f, y + 28f, fill);
        fill.setShader(null);
        fill.setXfermode(null);
        paper.restore();
    }

    private void eyes(float eyesOpen, String kind, float eyeFocus) {
        if (eyesOpen > 0.998f && "normal".equals(kind) && eyeFocus < 0.002f) {
            return;
        }
        drawImage(patch, 285f, 195f, 145f, 105f);
        fill.setColor(CREAM);
        fill.setShadowLayer(9f, 0, 0, 0xffffd6ad);
        stroke.setColor(CREAM);
        stroke.setShadowLayer(9f, 0, 0, 0xffffd6ad);
        float[] xs = {323.3f, 400.2f};
        for (int i = 0; i < xs.length; i++) {
            float x = xs[i];
            if ("happy".equals(kind) && eyesOpen > 0.8f) {
                stroke.setStrokeWidth(7f);
                path.reset();
                path.moveTo(x - 12f, 244f);
                path.quadTo(x, 224f, x + 12f, 244f);
                paper.drawPath(path, stroke);
            } else if (eyeFocus > 0.002f) {
                float height = 5f + 59f * eyesOpen;
                float top = 241.7f - height / 2f;
                float bottom = 241.7f + height / 2f;
                float half = 13.5f;
                float radius = 9f;
                float tilt = 4f * eyeFocus;
                float leftTop = top + (i == 0 ? -tilt : tilt);
                float rightTop = top + (i == 0 ? tilt : -tilt);
                float slope = (rightTop - leftTop) * radius / (2f * half);
                path.reset();
                path.moveTo(x - half, leftTop + radius);
                path.quadTo(x - half, leftTop, x - half + radius, leftTop + slope);
                path.lineTo(x + half - radius, rightTop - slope);
                path.quadTo(x + half, rightTop, x + half, rightTop + radius);
                path.lineTo(x + half, bottom - 11f);
                path.quadTo(x + half, bottom, x, bottom);
                path.quadTo(x - half, bottom, x - half, bottom - 11f);
                path.close();
                paper.drawPath(path, fill);
            } else {
                float height = 5f + 59f * eyesOpen;
                round(x - 13.5f, 241.7f - height / 2f, 27f, height, Math.min(13.5f, height / 2f), true);
            }
        }
        fill.setShadowLayer(0, 0, 0, 0);
        stroke.setShadowLayer(0, 0, 0, 0);
    }

    private void check(float seconds) {
        stroke.setColor(CHECK_GREEN);
        stroke.setStrokeWidth(8f);
        stroke.setShadowLayer(12f, 0, 0, 0xffc1f0d3);
        float amount = ease(seconds / 0.45f);
        path.reset();
        if (amount < 0.4f) {
            float part = amount / 0.4f;
            path.moveTo(600f, 224f);
            path.lineTo(600f + 16f * part, 224f + 16f * part);
        } else {
            float part = (amount - 0.4f) / 0.6f;
            path.moveTo(600f, 224f);
            path.lineTo(616f, 240f);
            path.lineTo(616f + 34f * part, 240f - 40f * part);
        }
        paper.drawPath(path, stroke);
        stroke.setShadowLayer(0, 0, 0, 0);
        if (seconds < 1.5f) {
            float life = clamp(seconds / 1.5f);
            fill.setColor(CREAM);
            fill.setAlpha((int) (255f * (float) Math.sin(Math.PI * life)));
            for (int i = 0; i < 9; i++) {
                float angle = i * TAU / 9f;
                spark(384f + (float) Math.cos(angle) * (195f + 45f * life),
                        245f + (float) Math.sin(angle) * (140f + 33f * life),
                        4f + 5f * (float) Math.sin(Math.PI * life));
            }
            fill.setAlpha(255);
        }
    }

    // Something left running: three dots that light up in turn, slower than work.
    private void dots(float seconds) {
        for (int i = 0; i < 3; i++) {
            float phase = (seconds / 1.8f - i / 3f) % 1f;
            if (phase < 0f) {
                phase += 1f;
            }
            float glow = (float) Math.max(0.0, Math.sin(Math.PI * phase));
            fill.setShader(null);
            fill.setColor(GREEN);
            fill.setAlpha((int) (255f * (0.25f + 0.75f * glow)));
            paper.drawCircle(598f + 24f * i, 196f - 4f * glow, 7f, fill);
        }
        fill.setAlpha(255);
    }

    private void zees(float seconds) {
        for (int i = 0; i < 3; i++) {
            float life = (seconds / 3f + i / 3f) % 1f;
            fill.setColor(VIOLET);
            fill.setAlpha((int) (255f * (0.25f + 0.75f * (float) Math.sin(Math.PI * life))));
            mark(600f + 48f * life, 234f - 83f * life, "Z", 17f + 20f * life, fill.getColor(), 0, 0);
        }
        fill.setAlpha(255);
    }

    private void mark(float x, float y, String text, float size, int color, int shadow, float blur) {
        fill.setColor(color);
        fill.setTextAlign(Paint.Align.CENTER);
        fill.setTextSize(size);
        fill.setTypeface(Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD));
        if (blur > 0f) {
            fill.setShadowLayer(blur, 0, 0, shadow);
        }
        Paint.FontMetrics metrics = fill.getFontMetrics();
        paper.drawText(text, x, y - (metrics.ascent + metrics.descent) / 2f, fill);
        fill.setShadowLayer(0, 0, 0, 0);
    }

    private void spark(float x, float y, float radius) {
        path.reset();
        path.moveTo(x, y - radius);
        path.quadTo(x + 1f, y - 1f, x + radius, y);
        path.quadTo(x + 1f, y + 1f, x, y + radius);
        path.quadTo(x - 1f, y + 1f, x - radius, y);
        path.quadTo(x - 1f, y - 1f, x, y - radius);
        path.close();
        paper.drawPath(path, fill);
    }

    private void round(float x, float y, float w, float h, float radius, boolean solid) {
        float limit = Math.max(0f, Math.min(radius, Math.min(Math.abs(w) / 2f, Math.abs(h) / 2f)));
        path.reset();
        path.addRoundRect(new RectF(x, y, x + w, y + h), limit, limit, Path.Direction.CW);
        paper.drawPath(path, solid ? fill : stroke);
    }

    private void drawImage(Bitmap bitmap, float x, float y, float w, float h) {
        if (bitmap == null) {
            return;
        }
        if (w <= 0f || h <= 0f) {
            paper.drawBitmap(bitmap, x, y, bitmapPaint);
            return;
        }
        dest.set(x, y, x + w, y + h);
        paper.drawBitmap(bitmap, null, dest, bitmapPaint);
    }

    private void buildBody() {
        body.moveTo(197, 249);
        body.quadTo(197, 235, 211, 235);
        body.lineTo(225, 235);
        body.quadTo(237, 235, 237, 219);
        body.lineTo(237, 214);
        body.quadTo(237, 201, 253, 201);
        body.lineTo(267, 201);
        body.quadTo(278, 201, 278, 187);
        body.lineTo(278, 171);
        body.lineTo(274, 158);
        body.lineTo(274, 127);
        body.quadTo(274, 99, 298, 96);
        body.lineTo(346, 94);
        body.quadTo(375, 96, 375, 119);
        body.lineTo(424, 119);
        body.quadTo(465, 120, 465, 143);
        body.lineTo(465, 163);
        body.quadTo(529, 164, 529, 187);
        body.lineTo(529, 224);
        body.quadTo(529, 236, 545, 238);
        body.quadTo(559, 239, 559, 254);
        body.lineTo(559, 292);
        body.quadTo(559, 314, 536, 315);
        body.lineTo(504, 319);
        body.lineTo(504, 339);
        body.quadTo(503, 355, 485, 356);
        body.lineTo(435, 356);
        body.lineTo(433, 376);
        body.quadTo(431, 396, 406, 396);
        body.lineTo(368, 396);
        body.quadTo(348, 396, 348, 377);
        body.lineTo(348, 371);
        body.lineTo(330, 371);
        body.quadTo(314, 371, 314, 355);
        body.lineTo(314, 347);
        body.quadTo(314, 337, 301, 337);
        body.lineTo(275, 337);
        body.quadTo(254, 337, 254, 316);
        body.lineTo(254, 301);
        body.quadTo(253, 294, 235, 294);
        body.lineTo(217, 294);
        body.quadTo(197, 291, 197, 276);
        body.close();
    }

    private static float clamp(float value) {
        return Math.max(0f, Math.min(1f, value));
    }

    private static float ease(float value) {
        value = clamp(value);
        return value * value * (3f - 2f * value);
    }

    private static float eyeTarget(String state, String battery) {
        if ("offline".equals(state)) {
            return 0f;
        }
        if ("empty".equals(battery)) {
            return 0.36f;
        }
        if ("work".equals(state)) {
            return 0.72f;
        }
        return 1f;
    }
}
