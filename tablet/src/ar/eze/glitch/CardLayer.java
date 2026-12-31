package ar.eze.glitch;

import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.os.SystemClock;
import android.text.TextPaint;
import android.text.TextUtils;
import android.view.MotionEvent;
import android.view.View;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.LinkedHashSet;

/**
 * The cards on top of the pet (a permission, a question, a chat waiting at the PC)
 * and the menu a tap on the pet opens. Everything is laid out in the picture's
 * units (768 wide) and scaled like the completion banner.
 */
final class CardLayer {
    private static final int INK = 0xff101017;
    // See-through, so the pet shows behind the card.
    private static final int PANEL = 0xa6201a2d;
    private static final int CREAM = 0xfffff0d6;
    private static final int VIOLET = 0xffd6baff;
    private static final int CORAL = 0xffff9c95;
    private static final int GREEN = 0xff8ce9a9;
    private static final int MUTED = 0xffaaa5ba;
    private static final int NEUTRAL = 0xb32e2642;
    private static final float PAD = 16f;
    private static final float BUTTON_H = 50f;
    private static final float OPTION_H = 48f;
    private static final float GAP = 10f;
    private static final long MENU_MS = 6000;
    private static final long APPS_MS = 10000;
    private static final int APP_COLUMNS = 5;
    private static final float TILE_H = 96f;
    private static final float ICON = 56f;
    private static final long TASKS_MS = 20000;
    private static final long CHATS_MS = 15000;
    private static final long TASKS_REFRESH_MS = 2000;
    private static final long ARM_MS = 4000;
    private static final int TASK_COLUMNS = 2;
    private static final float ROW_H = 60f;
    private static final float RUN_H = 40f;
    private static final float HEADER_H = 28f;
    // The battery, top left: the agent's icon, then one ring per quota window.
    private static final float LOGO = 28f;
    private static final float RING_CY = 30f;
    private static final float QUOTA_ROW_H = 66f;
    private static final long QUOTAS_MS = 8000;

    private static final int STYLE_PRIMARY = 0;
    private static final int STYLE_DANGER = 1;
    private static final int STYLE_NEUTRAL = 2;
    private static final int STYLE_PICKED = 3;
    private static final int STYLE_GHOST = 4;

    private static final class Hit {
        final RectF rect;
        final String id;

        Hit(RectF rect, String id) {
            this.rect = rect;
            this.id = id;
        }
    }

    private final View view;
    private final ArrayList<Hit> hits = new ArrayList<>();
    private final Paint panel = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint titlePaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint toolPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint detailPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint questionPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint buttonPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint labelPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final Paint iconPaint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    private final RectF box = new RectF();
    private final RectF arcBox = new RectF();
    private final Paint ringPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint ringText = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    // The other agents' quotas, opened with a tap on the battery.
    private boolean quotasOpen;
    private long quotasUntil;

    private String cardId = "";
    private long cardShownAt;
    private int step;
    private final ArrayList<LinkedHashSet<String>> picks = new ArrayList<>();
    private String pressed;
    private boolean downOnHit;
    private MonitorView monitor;
    private boolean menuOpen;
    // The menu shows the apps the PC can open instead of its buttons.
    private boolean appsOpen;
    private long menuUntil;
    // The menu shows the PC's apps by memory, to close one.
    private boolean tasksOpen;
    private long tasksFetchedAt;
    // The menu shows the chats, to bring one forward on the PC.
    private boolean chatsOpen;
    // The chats whose command-line runs are shown below them.
    private final java.util.HashSet<String> openRuns = new java.util.HashSet<>();
    // The app whose row was tapped once: a second tap closes it.
    private String armed;
    private long armedAt;

    CardLayer(View view) {
        this.view = view;
        titlePaint.setTextSize(14f);
        titlePaint.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        titlePaint.setColor(CREAM);
        toolPaint.setTextSize(14f);
        toolPaint.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        toolPaint.setColor(VIOLET);
        detailPaint.setTextSize(15f);
        detailPaint.setTypeface(Typeface.MONOSPACE);
        detailPaint.setColor(CREAM);
        questionPaint.setTextSize(17f);
        questionPaint.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        questionPaint.setColor(CREAM);
        buttonPaint.setTextSize(17f);
        buttonPaint.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        buttonPaint.setTextAlign(Paint.Align.CENTER);
        labelPaint.setTextSize(13f);
        labelPaint.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        labelPaint.setTextAlign(Paint.Align.CENTER);
        ringPaint.setStyle(Paint.Style.STROKE);
        ringPaint.setStrokeCap(Paint.Cap.ROUND);
        ringPaint.setStrokeWidth(3.4f);
        ringText.setTypeface(Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD));
        ringText.setTextAlign(Paint.Align.CENTER);
    }

    void setMonitor(MonitorView value) {
        monitor = value;
    }

    /** Draws on the view's canvas: scale turns picture units into pixels. */
    void draw(Canvas canvas, float scale, int width, int height) {
        long now = SystemClock.uptimeMillis();
        float screenW = width / scale;
        float screenH = height / scale;
        hits.clear();
        PetModel.Card card = PetModel.topCard();
        if (card == null) {
            cardId = "";
        } else {
            menuOpen = false;
            tasksOpen = false;
            chatsOpen = false;
            if (!card.id.equals(cardId)) {
                start(card, now);
            }
        }
        canvas.save();
        canvas.scale(scale, scale);
        if (card != null || menuOpen) {
            quotasOpen = false;
        }
        drawBattery(canvas, card == null, now);
        drawMuted(canvas, screenW, card == null);
        if (card != null) {
            drawCard(canvas, card, screenW, screenH, now);
        } else if (menuOpen && now < menuUntil) {
            drawMenu(canvas, screenW, screenH);
        } else {
            menuOpen = false;
            appsOpen = false;
            tasksOpen = false;
            chatsOpen = false;
            armed = null;
        }
        drawFlash(canvas, screenW, screenH);
        canvas.restore();
    }

    private void start(PetModel.Card card, long now) {
        cardId = card.id;
        cardShownAt = now;
        step = 0;
        picks.clear();
        for (int i = 0; i < card.questions.length; i++) {
            picks.add(new LinkedHashSet<String>());
        }
        pressed = null;
        view.announceForAccessibility(card.title + ". " + card.tool);
    }

    private void drawCard(Canvas canvas, PetModel.Card card, float screenW, float screenH, long now) {
        float cardW = Math.min(640f, screenW - 40f);
        float inner = cardW - 2f * PAD;
        PetModel.Card[] all = PetModel.cards();
        String counter = all.length > 1 ? "1 de " + all.length : "";

        // One line on top: what is asked (colored) and, at the right, who asks.
        String toolText = card.tool;
        ArrayList<String> body = new ArrayList<>();
        TextPaint bodyPaint = detailPaint;
        float bodyLine = 20f;
        PetModel.Question question = null;
        if (card.question()) {
            question = card.questions[Math.min(step, card.questions.length - 1)];
            toolText = question.header.length() > 0 ? question.header : "Te pregunta";
            if (card.questions.length > 1) {
                toolText += " · " + (step + 1) + " de " + card.questions.length;
            }
            if (question.multi) {
                toolText += " · podés elegir varias";
            }
            body = wrap(question.text, questionPaint, inner, 2);
            bodyPaint = questionPaint;
            bodyLine = 23f;
        } else if (card.permission() && card.detail.length() > 0) {
            body = wrap(card.detail, detailPaint, inner, 2);
        }
        float toolW = Math.min(toolPaint.measureText(toolText), inner * 0.6f);
        CharSequence tool = TextUtils.ellipsize(toolText, toolPaint, toolW, TextUtils.TruncateAt.END);
        String whoText = counter.isEmpty() ? card.title : card.title + " · " + counter;
        CharSequence who = TextUtils.ellipsize(whoText, titlePaint, inner - toolW - 16f, TextUtils.TruncateAt.END);

        float buttonsH = question != null ? OPTION_H + GAP + 38f : BUTTON_H;
        float cardH = PAD + 16f + (body.isEmpty() ? 0f : 6f + body.size() * bodyLine) + 12f + buttonsH + PAD;

        // At the bottom, so the pet's face and its "?" stay in sight.
        float entrance = ease((now - cardShownAt) / 240f);
        float left = (screenW - cardW) / 2f;
        float top = screenH - 12f - cardH + (1f - entrance) * (cardH + 12f);
        box.set(left, top, left + cardW, top + cardH);
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(PANEL);
        canvas.drawRoundRect(box, 16f, 16f, panel);
        panel.setStyle(Paint.Style.STROKE);
        panel.setStrokeWidth(1f);
        panel.setColor(card.permission() ? 0x80ffd19d : 0x66d6baff);
        canvas.drawRoundRect(box, 16f, 16f, panel);

        float x = left + PAD;
        float y = top + PAD + 12f;
        toolPaint.setColor(card.permission() ? 0xffffd19d : VIOLET);
        canvas.drawText(tool, 0, tool.length(), x, y, toolPaint);
        titlePaint.setColor(MUTED);
        canvas.drawText(who, 0, who.length(), left + cardW - PAD - titlePaint.measureText(who, 0, who.length()), y, titlePaint);
        y += 4f;
        if (!body.isEmpty()) {
            y += 6f;
            for (String line : body) {
                y += bodyLine;
                canvas.drawText(line, x, y - 5f, bodyPaint);
            }
        }
        y += 12f;

        if (question != null) {
            drawOptions(canvas, question, x, y, inner);
            float rowY = y + OPTION_H + GAP;
            if (question.multi) {
                float half = (inner - GAP) / 2f;
                button(canvas, "pc", "Responder en la PC", x, rowY, half, 38f, STYLE_GHOST, true);
                boolean ready = !picks.get(step).isEmpty();
                button(canvas, "done", step + 1 < card.questions.length ? "Siguiente" : "Listo",
                        x + half + GAP, rowY, half, 38f, STYLE_PRIMARY, ready);
            } else {
                button(canvas, "pc", "Responder en la PC", x, rowY, inner, 38f, STYLE_GHOST, true);
            }
        } else if (card.permission()) {
            float side = (inner - 2f * GAP) * 0.37f;
            float middle = inner - 2f * GAP - 2f * side;
            button(canvas, "deny", "Rechazar", x, y, side, BUTTON_H, STYLE_DANGER, true);
            button(canvas, "pc", "En la PC", x + side + GAP, y, middle, BUTTON_H, STYLE_GHOST, true);
            button(canvas, "allow", "Aprobar", x + side + middle + 2f * GAP, y, side, BUTTON_H, STYLE_PRIMARY, true);
        } else {
            float half = (inner - GAP) / 2f;
            button(canvas, "hide", "Ocultar", x, y, half, BUTTON_H, STYLE_GHOST, true);
            button(canvas, "pc", "Ir al chat", x + half + GAP, y, half, BUTTON_H, STYLE_PRIMARY, true);
        }
    }

    /** All the options in one row (up to four). */
    private void drawOptions(Canvas canvas, PetModel.Question question, float x, float y, float inner) {
        int count = question.options.length;
        float w = (inner - (count - 1) * GAP) / count;
        LinkedHashSet<String> picked = picks.get(step);
        for (int i = 0; i < count; i++) {
            String label = question.options[i];
            boolean on = picked.contains(label);
            String text = question.multi && on ? "✓ " + label : label;
            button(canvas, "opt:" + i, text, x + i * (w + GAP), y, w, OPTION_H, on ? STYLE_PICKED : STYLE_NEUTRAL, true);
        }
    }

    private void drawMenu(Canvas canvas, float screenW, float screenH) {
        if (appsOpen) {
            drawApps(canvas, screenW, screenH);
            return;
        }
        if (tasksOpen) {
            drawTasks(canvas, screenW, screenH);
            return;
        }
        if (chatsOpen) {
            drawChats(canvas, screenW, screenH);
            return;
        }
        float gap = 12f;
        // Five labelled buttons, then two square ones: the extra monitor and silent mode.
        float w = Math.min(130f, (screenW - 40f - 6f * gap - 2f * BUTTON_H) / 5f);
        float total = 5f * w + 6f * gap + 2f * BUTTON_H;
        float x = (screenW - total) / 2f;
        float y = screenH - 24f - BUTTON_H;
        box.set(x - 12f, y - 12f, x + total + 12f, y + BUTTON_H + 12f);
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(0xe6201a2d);
        canvas.drawRoundRect(box, 18f, 18f, panel);
        boolean away = PetModel.away();
        button(canvas, "focus", "Ir al chat", x, y, w, BUTTON_H, STYLE_PRIMARY, true);
        button(canvas, "chats", "Chats…", x + w + gap, y, w, BUTTON_H, STYLE_NEUTRAL,
                !away && PetModel.chats().length > 0);
        button(canvas, "apps", "Abrir…", x + 2f * (w + gap), y, w, BUTTON_H, STYLE_NEUTRAL,
                !away && PetModel.apps().length > 0);
        button(canvas, "tasks", "Cerrar…", x + 3f * (w + gap), y, w, BUTTON_H, STYLE_NEUTRAL, !away);
        button(canvas, "away", away ? "PC bloqueada" : "Me voy", x + 4f * (w + gap), y, w, BUTTON_H,
                STYLE_NEUTRAL, !away);
        boolean muted = Quiet.muted(view.getContext());
        float mx = x + 5f * (w + gap);
        boolean showing = monitor != null && monitor.wanted();
        boolean usable = !away && monitor != null && monitor.available();
        button(canvas, "monitor", "", mx, y, BUTTON_H, BUTTON_H, showing ? STYLE_PICKED : STYLE_NEUTRAL, usable);
        int ink = showing ? INK : CREAM;
        drawScreen(canvas, mx + BUTTON_H / 2f, y + BUTTON_H / 2f, usable ? ink : ink & 0x00ffffff | 110 << 24);
        mx += BUTTON_H + gap;
        button(canvas, "mute", "", mx, y, BUTTON_H, BUTTON_H, muted ? STYLE_PICKED : STYLE_NEUTRAL, true);
        drawSpeaker(canvas, mx + BUTTON_H / 2f, y + BUTTON_H / 2f, 22f, muted ? INK : CREAM, muted);
    }

    /** A monitor on its stand. */
    private void drawScreen(Canvas canvas, float cx, float cy, int color) {
        panel.setStyle(Paint.Style.STROKE);
        panel.setStrokeWidth(2f);
        panel.setStrokeCap(Paint.Cap.ROUND);
        panel.setColor(color);
        box.set(cx - 11f, cy - 9f, cx + 11f, cy + 5f);
        canvas.drawRoundRect(box, 2.5f, 2.5f, panel);
        canvas.drawLine(cx, cy + 5f, cx, cy + 9f, panel);
        canvas.drawLine(cx - 5f, cy + 9f, cx + 5f, cy + 9f, panel);
        panel.setStrokeCap(Paint.Cap.BUTT);
    }

    /** A speaker: with waves when it sounds, with a cross when it is silent. */
    private void drawSpeaker(Canvas canvas, float cx, float cy, float size, int color, boolean muted) {
        float u = size / 22f;
        float left = cx - 10f * u;
        android.graphics.Path cone = new android.graphics.Path();
        cone.moveTo(left, cy - 3.5f * u);
        cone.lineTo(left + 4.5f * u, cy - 3.5f * u);
        cone.lineTo(left + 10f * u, cy - 8.5f * u);
        cone.lineTo(left + 10f * u, cy + 8.5f * u);
        cone.lineTo(left + 4.5f * u, cy + 3.5f * u);
        cone.lineTo(left, cy + 3.5f * u);
        cone.close();
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(color);
        canvas.drawPath(cone, panel);
        panel.setStyle(Paint.Style.STROKE);
        panel.setStrokeWidth(2f * u);
        panel.setStrokeCap(Paint.Cap.ROUND);
        float sx = left + 14f * u;
        if (muted) {
            canvas.drawLine(sx, cy - 4.5f * u, sx + 7f * u, cy + 4.5f * u, panel);
            canvas.drawLine(sx, cy + 4.5f * u, sx + 7f * u, cy - 4.5f * u, panel);
        } else {
            arcBox.set(sx - 6f * u, cy - 5f * u, sx + 2f * u, cy + 5f * u);
            canvas.drawArc(arcBox, -50f, 100f, false, panel);
            arcBox.set(sx - 6f * u, cy - 9f * u, sx + 7f * u, cy + 9f * u);
            canvas.drawArc(arcBox, -50f, 100f, false, panel);
        }
        panel.setStrokeCap(Paint.Cap.BUTT);
    }

    /** Top right, while silent mode is on: a reminder, and a tap turns the sound back on. */
    private void drawMuted(Canvas canvas, float screenW, boolean interactive) {
        if (!Quiet.muted(view.getContext())) {
            return;
        }
        float size = 36f;
        box.set(screenW - 16f - size, RING_CY - size / 2f, screenW - 16f, RING_CY + size / 2f);
        panel.setStyle(Paint.Style.FILL);
        panel.setColor("unmute".equals(pressed) ? 0x59ffffff : 0x33ffffff);
        canvas.drawRoundRect(box, size / 2f, size / 2f, panel);
        drawSpeaker(canvas, box.centerX(), box.centerY(), 18f, MUTED, true);
        if (interactive) {
            hits.add(new Hit(new RectF(box.left - 10f, box.top - 10f, box.right + 10f, box.bottom + 10f), "unmute"));
        }
    }

    /** Where each line of the chats menu goes: a chat (in a column, or across both when
     * its runs are shown) or one of the runs it launched, below it. */
    private static final class ChatSlot {
        final PetModel.Chat chat;
        final PetModel.Run run;
        final int column;
        final boolean wide;
        final float y;

        ChatSlot(PetModel.Chat chat, PetModel.Run run, int column, boolean wide, float y) {
            this.chat = chat;
            this.run = run;
            this.column = column;
            this.wide = wide;
            this.y = y;
        }
    }

    private ArrayList<ChatSlot> chatSlots(PetModel.Chat[] chats) {
        ArrayList<ChatSlot> slots = new ArrayList<>();
        float y = 0f;
        int column = 0;
        for (PetModel.Chat chat : chats) {
            if (chat.runs.length > 0 && openRuns.contains(chat.id)) {
                if (column == 1) {
                    y += ROW_H + GAP;
                    column = 0;
                }
                slots.add(new ChatSlot(chat, null, 0, true, y));
                y += ROW_H + GAP;
                for (PetModel.Run run : chat.runs) {
                    slots.add(new ChatSlot(chat, run, 0, true, y));
                    y += RUN_H + GAP;
                }
            } else {
                slots.add(new ChatSlot(chat, null, column, false, y));
                if (column == 1) {
                    y += ROW_H + GAP;
                }
                column = 1 - column;
            }
        }
        return slots;
    }

    /** How tall the chats' lines are together. */
    private float chatsHeight(PetModel.Chat[] chats) {
        float bottom = ROW_H;
        for (ChatSlot slot : chatSlots(chats)) {
            bottom = Math.max(bottom, slot.y + (slot.run != null ? RUN_H : ROW_H));
        }
        return bottom;
    }

    /** The chats happening now or just finished, most urgent first, in two columns: a tap
     * brings one forward. Its "CLI" tag shows the runs it launched. */
    private void drawChats(Canvas canvas, float screenW, float screenH) {
        PetModel.Chat[] chats = PetModel.chats();
        float total = Math.min(680f, screenW - 40f);
        float w = (total - (TASK_COLUMNS - 1) * GAP) / TASK_COLUMNS;
        float x = (screenW - total) / 2f;
        float top = screenH - 24f - chatsHeight(chats);
        box.set(x - 12f, top - HEADER_H - 12f, x + total + 12f, screenH - 12f);
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(0xe6201a2d);
        canvas.drawRoundRect(box, 18f, 18f, panel);
        titlePaint.setColor(MUTED);
        canvas.drawText("Ir a un chat en la PC", x + 4f, top - 12f, titlePaint);
        if (chats.length == 0) {
            buttonPaint.setColor(MUTED);
            RectF rect = new RectF(x, top, x + total, top + ROW_H);
            canvas.drawText("Nada en marcha", rect.centerX(), baseline(rect, buttonPaint), buttonPaint);
            return;
        }
        long now = SystemClock.uptimeMillis() / 1000;
        for (ChatSlot slot : chatSlots(chats)) {
            float bx = x + slot.column * (w + GAP);
            float bw = slot.wide ? total : w;
            if (slot.run != null) {
                runRow(canvas, slot.run, bx + 28f, top + slot.y, bw - 28f, now);
            } else {
                chatRow(canvas, slot.chat, bx, top + slot.y, bw, now);
            }
        }
    }

    private void chatRow(Canvas canvas, PetModel.Chat chat, float x, float y, float w, long now) {
        String id = "chat:" + chat.id;
        RectF rect = new RectF(x, y, x + w, y + ROW_H);
        hits.add(new Hit(rect, id));
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(id.equals(pressed) ? 0x40ffffff : 0x26ffffff);
        canvas.drawRoundRect(rect, 14f, 14f, panel);
        float size = 40f;
        float textX;
        android.graphics.Bitmap bitmap = appBitmap(chat.app);
        float dotX;
        float dotY;
        if (bitmap != null) {
            RectF dst = new RectF(x + 10f, rect.centerY() - size / 2f, x + 10f + size, rect.centerY() + size / 2f);
            iconPaint.setAlpha(255);
            canvas.drawBitmap(bitmap, null, dst, iconPaint);
            textX = dst.right + 12f;
            dotX = dst.right - 2f;
            dotY = dst.bottom - 2f;
        } else {
            textX = x + 30f;
            dotX = x + 16f;
            dotY = rect.centerY();
        }
        // The state at a glance: a dot on the icon.
        panel.setColor(0xff201a2d);
        canvas.drawCircle(dotX, dotY, 8f, panel);
        panel.setColor(stateColor(chat.state));
        canvas.drawCircle(dotX, dotY, 5.5f, panel);
        float right = x + w - 10f;
        if (chat.runs.length > 0) {
            right = runsTag(canvas, chat, right, rect.centerY()) - 8f;
        }
        float textW = right - textX;
        questionPaint.setColor(CREAM);
        CharSequence name = TextUtils.ellipsize(chat.title, questionPaint, textW, TextUtils.TruncateAt.END);
        canvas.drawText(name, 0, name.length(), textX, y + 26f, questionPaint);
        String detail = chat.agent + " · " + stateLabel(chat.state, now - chat.since);
        if (chat.project.length() > 0 && !chat.project.equals(chat.title)) {
            detail += " · " + chat.project;
        }
        titlePaint.setColor(stateColor(chat.state));
        CharSequence line = TextUtils.ellipsize(detail, titlePaint, textW, TextUtils.TruncateAt.END);
        canvas.drawText(line, 0, line.length(), textX, y + 47f, titlePaint);
    }

    /** The green "▸ 2 CLI" tag at a chat's right edge; a tap opens or closes its runs.
     * Returns where the tag begins. */
    private float runsTag(Canvas canvas, PetModel.Chat chat, float right, float centerY) {
        String text = (openRuns.contains(chat.id) ? "▾ " : "▸ ") + chat.runs.length + " CLI";
        float tagW = labelPaint.measureText(text) + 20f;
        RectF tag = new RectF(right - tagW, centerY - 14f, right, centerY + 14f);
        String id = "runs:" + chat.id;
        // After the row's own hit: the last one added wins, so a tap on the tag only opens it.
        hits.add(new Hit(new RectF(tag.left - 8f, tag.top - 10f, tag.right + 8f, tag.bottom + 10f), id));
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(id.equals(pressed) ? 0x598ce9a9 : 0x338ce9a9);
        canvas.drawRoundRect(tag, 14f, 14f, panel);
        labelPaint.setColor(GREEN);
        canvas.drawText(text, tag.centerX(), baseline(tag, labelPaint), labelPaint);
        return tag.left;
    }

    /** A run a chat launched: shown only, a tap does nothing. */
    private void runRow(Canvas canvas, PetModel.Run run, float x, float y, float w, long now) {
        RectF rect = new RectF(x, y, x + w, y + RUN_H);
        // Its own hit so a tap on it neither goes anywhere nor closes the menu.
        hits.add(new Hit(rect, "run"));
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(0x14ffffff);
        canvas.drawRoundRect(rect, 12f, 12f, panel);
        panel.setColor(stateColor(run.state));
        canvas.drawCircle(x + 16f, rect.centerY(), 5f, panel);
        String state = "work".equals(run.state)
                ? "trabajando hace " + elapsed(now - run.since) : stateLabel(run.state, 0);
        titlePaint.setColor(stateColor(run.state));
        float stateW = titlePaint.measureText(state);
        canvas.drawText(state, x + w - 12f - stateW, baseline(rect, titlePaint), titlePaint);
        String name = run.agent + (run.title.length() > 0 && !run.title.equals(run.agent) ? " · " + run.title : "");
        titlePaint.setColor(CREAM);
        CharSequence line = TextUtils.ellipsize(name, titlePaint, w - 40f - stateW - 16f, TextUtils.TruncateAt.END);
        canvas.drawText(line, 0, line.length(), x + 30f, baseline(rect, titlePaint), titlePaint);
    }

    private static String stateLabel(String state, long seconds) {
        switch (state) {
            case "attention":
                return "te necesita";
            case "work":
                return "trabajando";
            case "done":
                return seconds < 60 ? "terminó recién" : "terminó hace " + elapsed(seconds);
            case "background":
                return "segundo plano";
            default:
                return "sin actividad";
        }
    }

    /** 40 s, 3 min, 2 h, 1 d. */
    private static String elapsed(long seconds) {
        seconds = Math.max(0, seconds);
        if (seconds < 60) {
            return seconds + " s";
        }
        if (seconds < 3600) {
            return (seconds / 60) + " min";
        }
        if (seconds < 86400) {
            return (seconds / 3600) + " h";
        }
        return (seconds / 86400) + " d";
    }

    private static int stateColor(String state) {
        switch (state) {
            case "attention":
                return CORAL;
            case "work":
                return GREEN;
            case "done":
                return VIOLET;
            case "background":
                return GREEN;
            default:
                return MUTED;
        }
    }

    private static android.graphics.Bitmap appBitmap(String appId) {
        for (PetModel.App app : PetModel.apps()) {
            if (app.id.equals(appId)) {
                return app.bitmap;
            }
        }
        return null;
    }

    private static PetModel.Chat chat(String id) {
        for (PetModel.Chat chat : PetModel.chats()) {
            if (chat.id.equals(id)) {
                return chat;
            }
        }
        return null;
    }

    /** The PC's apps that use the most memory, in two columns: a tap arms a row, a
     * second tap ends the app. */
    private void drawTasks(Canvas canvas, float screenW, float screenH) {
        long now = SystemClock.uptimeMillis();
        if (now - tasksFetchedAt > TASKS_REFRESH_MS) {
            tasksFetchedAt = now;
            GlitchClient.fetchTasks();
        }
        if (armed != null && now - armedAt > ARM_MS) {
            armed = null;
        }
        PetModel.Task[] tasks = PetModel.tasks();
        int count = tasks == null ? 0 : tasks.length;
        int rows = Math.max(1, (count + TASK_COLUMNS - 1) / TASK_COLUMNS);
        float total = Math.min(680f, screenW - 40f);
        float w = (total - (TASK_COLUMNS - 1) * GAP) / TASK_COLUMNS;
        float x = (screenW - total) / 2f;
        float top = screenH - 24f - rows * ROW_H - (rows - 1) * GAP;
        box.set(x - 12f, top - HEADER_H - 12f, x + total + 12f, screenH - 12f);
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(0xe6201a2d);
        canvas.drawRoundRect(box, 18f, 18f, panel);
        titlePaint.setColor(MUTED);
        canvas.drawText("Cerrar en la PC · lo que más memoria usa", x + 4f, top - 12f, titlePaint);
        if (count == 0) {
            buttonPaint.setColor(MUTED);
            RectF rect = new RectF(x, top, x + total, top + ROW_H);
            canvas.drawText(tasks == null ? "Midiendo…" : "No hay apps para cerrar", rect.centerX(),
                    baseline(rect, buttonPaint), buttonPaint);
            return;
        }
        for (int i = 0; i < count; i++) {
            float bx = x + (i % TASK_COLUMNS) * (w + GAP);
            float by = top + (i / TASK_COLUMNS) * (ROW_H + GAP);
            taskRow(canvas, tasks[i], bx, by, w);
        }
    }

    private void taskRow(Canvas canvas, PetModel.Task task, float x, float y, float w) {
        String id = "task:" + task.id;
        RectF rect = new RectF(x, y, x + w, y + ROW_H);
        boolean closing = task.closing;
        boolean isArmed = task.id.equals(armed);
        if (!closing) {
            hits.add(new Hit(rect, id));
        }
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(isArmed ? 0x40ff9c95 : id.equals(pressed) ? 0x40ffffff : 0x26ffffff);
        canvas.drawRoundRect(rect, 14f, 14f, panel);
        if (isArmed) {
            panel.setStyle(Paint.Style.STROKE);
            panel.setStrokeWidth(1.5f);
            panel.setColor(CORAL);
            canvas.drawRoundRect(rect, 14f, 14f, panel);
        }
        float size = 40f;
        float textX = x + 12f;
        if (task.bitmap != null) {
            RectF dst = new RectF(x + 10f, rect.centerY() - size / 2f, x + 10f + size, rect.centerY() + size / 2f);
            iconPaint.setAlpha(closing ? 110 : 255);
            canvas.drawBitmap(task.bitmap, null, dst, iconPaint);
            textX = dst.right + 12f;
        }
        float textW = x + w - 10f - textX;
        String detail;
        int detailColor = MUTED;
        if (isArmed) {
            detail = "Tocá otra vez para cerrar";
            detailColor = CORAL;
        } else if (closing) {
            detail = "Cerrando…";
        } else {
            detail = memory(task.memory) + " · CPU " + cpu(task.cpu)
                    + (task.background ? " · sin ventana" : "");
        }
        questionPaint.setColor(closing ? MUTED : CREAM);
        CharSequence name = TextUtils.ellipsize(task.label, questionPaint, textW, TextUtils.TruncateAt.END);
        canvas.drawText(name, 0, name.length(), textX, y + 26f, questionPaint);
        titlePaint.setColor(detailColor);
        CharSequence line = TextUtils.ellipsize(detail, titlePaint, textW, TextUtils.TruncateAt.END);
        canvas.drawText(line, 0, line.length(), textX, y + 47f, titlePaint);
        questionPaint.setColor(CREAM);
    }

    private static final java.util.Locale SPANISH = new java.util.Locale("es", "AR");

    private static String memory(long bytes) {
        double mb = bytes / 1048576.0;
        if (mb < 1000) {
            return Math.round(mb) + " MB";
        }
        return String.format(SPANISH, "%.1f GB", mb / 1024.0);
    }

    private static String cpu(double percent) {
        return percent >= 10 ? Math.round(percent) + " %" : String.format(SPANISH, "%.1f %%", percent);
    }

    private static PetModel.Task task(String id) {
        PetModel.Task[] tasks = PetModel.tasks();
        if (tasks != null) {
            for (PetModel.Task task : tasks) {
                if (task.id.equals(id)) {
                    return task;
                }
            }
        }
        return null;
    }

    /** The apps the PC can open: an icon with its name below, in rows of five at the bottom. */
    private void drawApps(Canvas canvas, float screenW, float screenH) {
        PetModel.App[] apps = PetModel.apps();
        int rows = Math.max(1, (apps.length + APP_COLUMNS - 1) / APP_COLUMNS);
        float total = Math.min(680f, screenW - 40f);
        float w = (total - (APP_COLUMNS - 1) * GAP) / APP_COLUMNS;
        float x = (screenW - total) / 2f;
        float top = screenH - 24f - rows * TILE_H - (rows - 1) * GAP;
        box.set(x - 12f, top - 12f, x + total + 12f, screenH - 12f);
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(0xe6201a2d);
        canvas.drawRoundRect(box, 18f, 18f, panel);
        boolean enabled = !PetModel.away();
        for (int i = 0; i < apps.length; i++) {
            float bx = x + (i % APP_COLUMNS) * (w + GAP);
            float by = top + (i / APP_COLUMNS) * (TILE_H + GAP);
            tile(canvas, apps[i], bx, by, w, enabled);
        }
    }

    private void tile(Canvas canvas, PetModel.App app, float x, float y, float w, boolean enabled) {
        String id = "app:" + app.id;
        RectF rect = new RectF(x, y, x + w, y + TILE_H);
        if (enabled) {
            hits.add(new Hit(rect, id));
        }
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(enabled && id.equals(pressed) ? 0x40ffffff : 0x26ffffff);
        canvas.drawRoundRect(rect, 14f, 14f, panel);
        int alpha = enabled ? 255 : 90;
        android.graphics.Bitmap bitmap = app.bitmap;
        if (bitmap == null) {
            // No icon yet: the name alone, centered.
            buttonPaint.setColor(CREAM);
            buttonPaint.setAlpha(alpha);
            CharSequence label = TextUtils.ellipsize(app.label, buttonPaint, w - 14f, TextUtils.TruncateAt.END);
            canvas.drawText(label, 0, label.length(), rect.centerX(), baseline(rect, buttonPaint), buttonPaint);
            return;
        }
        float iconTop = y + 10f;
        RectF dst = new RectF(rect.centerX() - ICON / 2f, iconTop, rect.centerX() + ICON / 2f, iconTop + ICON);
        iconPaint.setAlpha(alpha);
        canvas.drawBitmap(bitmap, null, dst, iconPaint);
        labelPaint.setColor(MUTED);
        labelPaint.setAlpha(enabled ? 255 : 110);
        CharSequence label = TextUtils.ellipsize(app.label, labelPaint, w - 10f, TextUtils.TruncateAt.END);
        canvas.drawText(label, 0, label.length(), rect.centerX(), y + TILE_H - 11f, labelPaint);
    }

    /** How tall the open menu is, so a flash shows above it. */
    private float menuHeight() {
        if (!menuOpen) {
            return 0f;
        }
        if (tasksOpen || chatsOpen) {
            if (chatsOpen) {
                return HEADER_H + chatsHeight(PetModel.chats()) + 36f;
            }
            PetModel.Task[] tasks = PetModel.tasks();
            int count = tasks == null ? 0 : tasks.length;
            int rows = Math.max(1, (count + TASK_COLUMNS - 1) / TASK_COLUMNS);
            return HEADER_H + rows * ROW_H + (rows - 1) * GAP + 36f;
        }
        if (!appsOpen) {
            return BUTTON_H + 36f;
        }
        int rows = Math.max(1, (PetModel.apps().length + APP_COLUMNS - 1) / APP_COLUMNS);
        return rows * TILE_H + (rows - 1) * GAP + 36f;
    }

    /** The quota of the agent shown, with its icon. When other agents have a quota too,
     * a tag says how many, and a tap opens their list below. */
    private void drawBattery(Canvas canvas, boolean interactive, long now) {
        PetModel.Shot shot = PetModel.get();
        float x = 16f;
        if (shot.quotaApp.length() > 0 || shot.quotaAgent.length() > 0) {
            drawLogo(canvas, shot.quotaApp, shot.quotaAgent, x, RING_CY);
            x += LOGO + 10f;
        }
        float right = drawRings(canvas, shot.rings, x, RING_CY);
        PetModel.Quota[] others = shot.others;
        if (!interactive || others.length == 0) {
            quotasOpen = false;
            return;
        }
        String tag = quotasOpen ? "\u25b4" : "+" + others.length;
        labelPaint.setTextSize(13f);
        float tagW = Math.max(30f, labelPaint.measureText(tag) + 16f);
        box.set(right + 10f, RING_CY - 12f, right + 10f + tagW, RING_CY + 12f);
        panel.setStyle(Paint.Style.FILL);
        panel.setColor("quotas".equals(pressed) ? 0x59ffffff : 0x33ffffff);
        canvas.drawRoundRect(box, 12f, 12f, panel);
        labelPaint.setColor(CREAM);
        canvas.drawText(tag, box.centerX(), baseline(box, labelPaint), labelPaint);
        hits.add(new Hit(new RectF(4f, 2f, box.right + 10f, RING_CY + 46f), "quotas"));
        if (!quotasOpen || now >= quotasUntil) {
            quotasOpen = false;
            return;
        }
        // The list: one row per agent, its icon and its rings.
        float top = RING_CY + 52f;
        float width = 0f;
        for (PetModel.Quota quota : others) {
            width = Math.max(width, LOGO + 10f + ringsWidth(quota.rings));
        }
        RectF list = new RectF(8f, top, 8f + width + 28f, top + others.length * QUOTA_ROW_H + 8f);
        hits.add(new Hit(list, "quotas"));
        panel.setColor(0xe6201a2d);
        canvas.drawRoundRect(list, 16f, 16f, panel);
        for (int i = 0; i < others.length; i++) {
            float cy = top + 4f + i * QUOTA_ROW_H + 26f;
            drawLogo(canvas, others[i].app, others[i].agent, list.left + 14f, cy);
            drawRings(canvas, others[i].rings, list.left + 14f + LOGO + 10f, cy);
        }
    }

    /** An agent's icon, or its initial in a circle while the icon has not arrived. */
    private void drawLogo(Canvas canvas, String app, String agent, float x, float cy) {
        android.graphics.Bitmap bitmap = appBitmap(app);
        if (bitmap != null) {
            RectF dst = new RectF(x, cy - LOGO / 2f, x + LOGO, cy + LOGO / 2f);
            iconPaint.setAlpha(255);
            canvas.drawBitmap(bitmap, null, dst, iconPaint);
            return;
        }
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(0x40ffffff);
        canvas.drawCircle(x + LOGO / 2f, cy, LOGO / 2f, panel);
        String name = agent.length() > 0 ? agent : app;
        if (name.length() > 0) {
            ringCenter(canvas, name.substring(0, 1).toUpperCase(), x + LOGO / 2f, cy, 14f, CREAM);
        }
    }

    private static float ringRadius(int count) {
        return count > 3 ? 16f : 20f;
    }

    private static float ringGap(int count) {
        return count > 3 ? 10f : 14f;
    }

    private static float ringsWidth(PetModel.Ring[] rings) {
        int count = Math.max(1, Math.min(rings.length, 4));
        return count * 2f * ringRadius(count) + (count - 1) * ringGap(count);
    }

    /** One ring per window, or a dash when the quota is unknown. Returns the right edge. */
    private float drawRings(Canvas canvas, PetModel.Ring[] rings, float x, float cy) {
        boolean unknown = rings.length == 0;
        int count = unknown ? 1 : Math.min(rings.length, 4);
        float radius = ringRadius(count);
        float step = 2f * radius + ringGap(count);
        for (int i = 0; i < count; i++) {
            float cx = x + radius + i * step;
            if (unknown) {
                drawRing(canvas, cx, cy, radius, true, 0, "");
            } else {
                drawRing(canvas, cx, cy, radius, false, rings[i].used, rings[i].label);
            }
        }
        return x + ringsWidth(rings);
    }

    private void drawRing(Canvas canvas, float cx, float cy, float radius, boolean unknown, int used, String label) {
        used = Math.max(0, Math.min(100, used));
        ringPaint.setColor(0x59aaa5ba);
        canvas.drawCircle(cx, cy, radius, ringPaint);
        int color = unknown ? MUTED : used >= 90 ? CORAL : used >= 60 ? 0xffffd19d : VIOLET;
        if (!unknown && used > 0) {
            ringPaint.setColor(color);
            arcBox.set(cx - radius, cy - radius, cx + radius, cy + radius);
            canvas.drawArc(arcBox, -90f, 360f * used / 100f, false, ringPaint);
        }
        ringCenter(canvas, unknown ? "\u2013" : Integer.toString(used), cx, cy,
                unknown ? 18f : used > 99 ? 12f : 14f, color);
        if (!unknown && label.length() > 0) {
            ringCenter(canvas, label, cx, cy + radius + 13f, 11f, color);
        }
    }

    private void ringCenter(Canvas canvas, String text, float x, float y, float size, int color) {
        ringText.setTextSize(size);
        ringText.setColor(color);
        Paint.FontMetrics metrics = ringText.getFontMetrics();
        canvas.drawText(text, x, y - (metrics.ascent + metrics.descent) / 2f, ringText);
    }

    private void drawFlash(Canvas canvas, float screenW, float screenH) {
        String text = PetModel.flashText();
        if (text == null) {
            return;
        }
        float w = buttonPaint.measureText(text) + 40f;
        // Above the menu, or at the top while a card fills the bottom.
        float y = PetModel.topCard() != null ? 14f : screenH - 24f - 44f - menuHeight();
        box.set((screenW - w) / 2f, y, (screenW + w) / 2f, y + 44f);
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(0xf2201a2d);
        canvas.drawRoundRect(box, 22f, 22f, panel);
        buttonPaint.setColor(CREAM);
        canvas.drawText(text, box.centerX(), baseline(box, buttonPaint), buttonPaint);
    }

    private void button(Canvas canvas, String id, String text, float x, float y, float w, float h,
                        int style, boolean enabled) {
        RectF rect = new RectF(x, y, x + w, y + h);
        if (enabled) {
            hits.add(new Hit(rect, id));
        }
        boolean down = enabled && id.equals(pressed);
        int fill;
        int ink;
        switch (style) {
            case STYLE_PRIMARY:
                fill = GREEN;
                ink = INK;
                break;
            case STYLE_DANGER:
                fill = 0x33ff9c95;
                ink = CORAL;
                break;
            case STYLE_PICKED:
                fill = VIOLET;
                ink = INK;
                break;
            case STYLE_GHOST:
                fill = 0x00000000;
                ink = MUTED;
                break;
            default:
                fill = NEUTRAL;
                ink = CREAM;
        }
        panel.setStyle(Paint.Style.FILL);
        panel.setColor(fill);
        if (!enabled) {
            panel.setAlpha(90);
        }
        canvas.drawRoundRect(rect, 12f, 12f, panel);
        if (style == STYLE_DANGER || style == STYLE_GHOST) {
            panel.setStyle(Paint.Style.STROKE);
            panel.setStrokeWidth(style == STYLE_GHOST ? 1f : 1.5f);
            panel.setColor(style == STYLE_GHOST ? 0x80aaa5ba : CORAL);
            canvas.drawRoundRect(rect, 12f, 12f, panel);
        }
        if (down) {
            panel.setStyle(Paint.Style.FILL);
            panel.setColor(0x40ffffff);
            canvas.drawRoundRect(rect, 12f, 12f, panel);
        }
        buttonPaint.setColor(ink);
        if (!enabled) {
            buttonPaint.setAlpha(110);
        }
        CharSequence label = TextUtils.ellipsize(text, buttonPaint, w - 18f, TextUtils.TruncateAt.END);
        canvas.drawText(label, 0, label.length(), rect.centerX(), baseline(rect, buttonPaint), buttonPaint);
    }

    boolean touch(MotionEvent event, float scale) {
        float x = event.getX() / scale;
        float y = event.getY() / scale;
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                pressed = hitAt(x, y);
                downOnHit = pressed != null;
                view.invalidate();
                return true;
            case MotionEvent.ACTION_MOVE:
                if (pressed != null && !pressed.equals(hitAt(x, y))) {
                    pressed = null;
                    view.invalidate();
                }
                return true;
            case MotionEvent.ACTION_UP:
                String target = pressed;
                pressed = null;
                if (target != null && target.equals(hitAt(x, y))) {
                    perform(target);
                } else if (!downOnHit && quotasOpen) {
                    // A tap outside the quotas list only closes it.
                    quotasOpen = false;
                } else if (!downOnHit && PetModel.topCard() == null) {
                    // A tap on the pet opens the menu; a tap beside it closes it.
                    menuOpen = !menuOpen;
                    appsOpen = false;
                    tasksOpen = false;
                    chatsOpen = false;
                    armed = null;
                    menuUntil = SystemClock.uptimeMillis() + MENU_MS;
                }
                view.invalidate();
                return true;
            case MotionEvent.ACTION_CANCEL:
                pressed = null;
                view.invalidate();
                return true;
            default:
                return true;
        }
    }

    /** Volume keys answer a permission card: up approves, down rejects. */
    boolean volume(boolean up) {
        PetModel.Card card = PetModel.topCard();
        if (card == null || !card.permission() || !card.id.equals(cardId)) {
            return false;
        }
        perform(up ? "allow" : "deny");
        return true;
    }

    boolean handlesVolume() {
        PetModel.Card card = PetModel.topCard();
        return card != null && card.permission();
    }

    private static String appLabel(String appId) {
        for (PetModel.App app : PetModel.apps()) {
            if (app.id.equals(appId)) {
                return app.label;
            }
        }
        return appId;
    }

    private String hitAt(float x, float y) {
        for (int i = hits.size() - 1; i >= 0; i--) {
            Hit hit = hits.get(i);
            if (hit.rect.contains(x, y)) {
                return hit.id;
            }
        }
        return null;
    }

    private void perform(String id) {
        if ("mute".equals(id) || "unmute".equals(id)) {
            boolean on = "mute".equals(id) && !Quiet.muted(view.getContext());
            Quiet.set(view.getContext(), on);
            menuOpen = false;
            PetModel.flash(on ? "Silencio activado" : "Sonido activado");
            view.announceForAccessibility(on ? "Silencio activado" : "Sonido activado");
            return;
        }
        if ("monitor".equals(id)) {
            menuOpen = false;
            if (monitor != null && monitor.available()) {
                boolean on = !monitor.wanted();
                monitor.turn(on);
                PetModel.flash(on ? "Para apagarlo: tres dedos, 1 segundo" : "Monitor apagado");
            }
            return;
        }
        if ("quotas".equals(id)) {
            quotasOpen = !quotasOpen;
            quotasUntil = SystemClock.uptimeMillis() + QUOTAS_MS;
            menuOpen = false;
            appsOpen = false;
            tasksOpen = false;
            chatsOpen = false;
            armed = null;
            return;
        }
        if ("apps".equals(id)) {
            appsOpen = true;
            menuUntil = SystemClock.uptimeMillis() + APPS_MS;
            return;
        }
        if ("chats".equals(id)) {
            chatsOpen = true;
            openRuns.clear();
            menuUntil = SystemClock.uptimeMillis() + CHATS_MS;
            return;
        }
        if ("run".equals(id)) {
            menuUntil = SystemClock.uptimeMillis() + CHATS_MS;
            return;
        }
        if (id.startsWith("runs:")) {
            String chat = id.substring(5);
            if (!openRuns.remove(chat)) {
                openRuns.add(chat);
            }
            menuUntil = SystemClock.uptimeMillis() + CHATS_MS;
            return;
        }
        if (id.startsWith("chat:")) {
            menuOpen = false;
            chatsOpen = false;
            PetModel.Chat picked = chat(id.substring(5));
            final String label = picked == null ? "el chat" : picked.title;
            PetModel.flash("Yendo a " + label + "…");
            GlitchClient.focusChat(id.substring(5), new GlitchClient.Done() {
                @Override
                public void run(boolean ok, String error) {
                    if (!ok) {
                        PetModel.flash(error.endsWith(":no chat") ? "Ese chat ya terminó" : "No encontré la ventana de " + label);
                    }
                }
            });
            return;
        }
        if ("tasks".equals(id)) {
            tasksOpen = true;
            armed = null;
            tasksFetchedAt = 0;
            menuUntil = SystemClock.uptimeMillis() + TASKS_MS;
            return;
        }
        if (id.startsWith("task:")) {
            long now = SystemClock.uptimeMillis();
            menuUntil = now + TASKS_MS;
            final PetModel.Task task = task(id.substring(5));
            if (task == null || task.closing) {
                return;
            }
            if (!task.id.equals(armed)) {
                armed = task.id;
                armedAt = now;
                return;
            }
            armed = null;
            task.closing = true;
            PetModel.flash("Cerrando " + task.label + "…");
            GlitchClient.close(task.id, new GlitchClient.Done() {
                @Override
                public void run(boolean ok, String error) {
                    tasksFetchedAt = 0;
                    if (ok) {
                        PetModel.flash(task.label + " cerrada");
                        return;
                    }
                    task.closing = false;
                    if (error.endsWith(":gone")) {
                        PetModel.flash(task.label + " ya no está abierta");
                    } else if (error.endsWith(":denied")) {
                        PetModel.flash("Windows no dejó cerrar " + task.label);
                    } else {
                        PetModel.flash("No pude cerrar " + task.label);
                    }
                }
            });
            return;
        }
        if (id.startsWith("app:")) {
            menuOpen = false;
            appsOpen = false;
            final String label = appLabel(id.substring(4));
            PetModel.flash("Abriendo " + label + "…");
            GlitchClient.open(id.substring(4), new GlitchClient.Done() {
                @Override
                public void run(boolean ok, String error) {
                    if (!ok) {
                        PetModel.flash("No pude abrir " + label);
                    }
                }
            });
            return;
        }
        if ("focus".equals(id)) {
            menuOpen = false;
            GlitchClient.action("focus", new GlitchClient.Done() {
                @Override
                public void run(boolean ok, String error) {
                    if (!ok) {
                        PetModel.flash("No encontré la ventana del chat");
                    }
                }
            });
            return;
        }
        if ("away".equals(id)) {
            menuOpen = false;
            GlitchClient.action("away", new GlitchClient.Done() {
                @Override
                public void run(boolean ok, String error) {
                    PetModel.flash(ok ? "PC bloqueada" : "No pude bloquear la PC");
                }
            });
            return;
        }
        PetModel.Card card = PetModel.topCard();
        if (card == null || !card.id.equals(cardId)) {
            return;
        }
        JSONObject body = new JSONObject();
        try {
            if ("allow".equals(id) || "deny".equals(id)) {
                body.put("decision", id);
            } else if ("pc".equals(id)) {
                body.put("action", "pc");
            } else if ("hide".equals(id)) {
                body.put("action", "hide");
            } else if (id.startsWith("opt:") && card.question()) {
                PetModel.Question question = card.questions[step];
                String label = question.options[Integer.parseInt(id.substring(4))];
                LinkedHashSet<String> picked = picks.get(step);
                if (question.multi) {
                    if (!picked.remove(label)) {
                        picked.add(label);
                    }
                    return;
                }
                picked.clear();
                picked.add(label);
                if (!next(card)) {
                    return;
                }
                body.put("answers", answers(card));
            } else if ("done".equals(id) && card.question()) {
                if (picks.get(step).isEmpty() || !next(card)) {
                    return;
                }
                body.put("answers", answers(card));
            } else {
                return;
            }
        } catch (Exception error) {
            return;
        }
        final String sent = card.id;
        GlitchClient.answer(sent, body, new GlitchClient.Done() {
            @Override
            public void run(boolean ok, String error) {
                if (!ok) {
                    PetModel.restore(sent);
                    PetModel.flash(error.startsWith("http 409") ? "Ya se respondió en la PC" : "No llegó a la PC");
                }
            }
        });
    }

    /** Moves to the next question; true when all are answered. */
    private boolean next(PetModel.Card card) {
        if (step + 1 < card.questions.length) {
            step++;
            return false;
        }
        return true;
    }

    private JSONObject answers(PetModel.Card card) throws Exception {
        JSONObject answers = new JSONObject();
        for (int i = 0; i < card.questions.length; i++) {
            JSONArray labels = new JSONArray();
            for (String label : picks.get(i)) {
                labels.put(label);
            }
            answers.put(card.questions[i].text, labels);
        }
        return answers;
    }

    private static ArrayList<String> wrap(String text, TextPaint paint, float width, int maxLines) {
        ArrayList<String> lines = new ArrayList<>();
        String[] paragraphs = text.replace('\t', ' ').split("\n");
        boolean cut = false;
        for (int p = 0; p < paragraphs.length && !cut; p++) {
            String rest = paragraphs[p].trim();
            if (rest.length() == 0) {
                continue;
            }
            while (rest.length() > 0) {
                if (lines.size() == maxLines) {
                    cut = true;
                    break;
                }
                int fit = paint.breakText(rest, true, width, null);
                if (fit >= rest.length()) {
                    lines.add(rest);
                    rest = "";
                    break;
                }
                int space = rest.lastIndexOf(' ', fit);
                int end = space > fit / 2 ? space : Math.max(1, fit);
                lines.add(rest.substring(0, end));
                rest = rest.substring(end).trim();
            }
            if (rest.length() > 0) {
                cut = true;
            }
        }
        if (cut && !lines.isEmpty()) {
            String last = lines.get(lines.size() - 1);
            while (last.length() > 0 && paint.measureText(last + "…") > width) {
                last = last.substring(0, last.length() - 1);
            }
            lines.set(lines.size() - 1, last + "…");
        }
        return lines;
    }

    private static float baseline(RectF rect, Paint paint) {
        return rect.centerY() - (paint.ascent() + paint.descent()) / 2f;
    }

    private static float ease(float value) {
        value = Math.max(0f, Math.min(1f, value));
        return value * value * (3f - 2f * value);
    }
}
