package ar.eze.glitch;

/** The picture the tablet is showing. Replaced as a whole so a frame never mixes two polls. */
final class PetModel {
    static final class Ring {
        final int used;
        final String label;

        Ring(int used, String label) {
            this.used = used;
            this.label = label == null ? "" : label;
        }
    }

    static final class Shot {
        final String state;
        final String battery;
        final String title;
        final String detail;
        final Ring[] rings;
        // Whose quota the rings are: the "Abrir…" app whose icon shows it, and its name.
        final String quotaApp;
        final String quotaAgent;
        // The other agents' quotas, for the list a tap on the battery opens.
        final Quota[] others;

        Shot(String state, String battery, String title, String detail, Ring[] rings,
             String quotaApp, String quotaAgent, Quota[] others) {
            this.state = state;
            this.battery = battery;
            this.title = title;
            this.detail = detail;
            this.rings = rings == null ? new Ring[0] : rings;
            this.quotaApp = quotaApp == null ? "" : quotaApp;
            this.quotaAgent = quotaAgent == null ? "" : quotaAgent;
            this.others = others == null ? new Quota[0] : others;
        }
    }

    /** One agent's quota: its icon's app, its name and its rings. */
    static final class Quota {
        final String app;
        final String agent;
        final Ring[] rings;

        Quota(String app, String agent, Ring[] rings) {
            this.app = app == null ? "" : app;
            this.agent = agent == null ? "" : agent;
            this.rings = rings == null ? new Ring[0] : rings;
        }
    }

    static final class Notice {
        static final long DURATION_MS = 10_000;
        final String label;
        long shownAt;

        Notice(String label) {
            this.label = label;
        }
    }

    static final class Question {
        final String text;
        final String header;
        final String[] options;
        final boolean multi;

        Question(String text, String header, String[] options, boolean multi) {
            this.text = text;
            this.header = header == null ? "" : header;
            this.options = options;
            this.multi = multi;
        }
    }

    /** Something waiting on the tablet: a permission, a question or a chat that needs the PC. */
    static final class Card {
        final String id;
        final String kind;
        final String title;
        final String tool;
        final String detail;
        final Question[] questions;

        Card(String id, String kind, String title, String tool, String detail, Question[] questions) {
            this.id = id;
            this.kind = kind;
            this.title = title;
            this.tool = tool;
            this.detail = detail;
            this.questions = questions == null ? new Question[0] : questions;
        }

        boolean permission() {
            return "permission".equals(kind);
        }

        boolean question() {
            return "question".equals(kind) && questions.length > 0;
        }
    }

    /** An app the "Abrir…" menu can open on the PC. */
    static final class App {
        final String id;
        final String label;
        // The icon's version on the PC; "" when it has none.
        final String icon;
        // Downloaded from the PC; null until then (the label shows alone).
        volatile android.graphics.Bitmap bitmap;

        App(String id, String label, String icon) {
            this.id = id;
            this.label = label;
            this.icon = icon;
        }
    }

    private static volatile App[] apps = new App[0];

    static void publishApps(App[] fresh) {
        apps = fresh;
    }

    static App[] apps() {
        return apps;
    }

    /** A chat the "Chats…" menu can bring forward on the PC. */
    static final class Chat {
        final String id;
        final String agent;
        final String title;
        final String project;
        final String state;
        // The "Abrir…" app whose icon it shows; "" for none.
        final String app;
        // When it last changed (finished, for one that finished), in uptime seconds.
        final long since;
        // The command-line runs it launched that are still working.
        final Run[] runs;

        Chat(String id, String agent, String title, String project, String state, String app,
             long since, Run[] runs) {
            this.id = id;
            this.agent = agent;
            this.title = title;
            this.project = project;
            this.state = state;
            this.app = app;
            this.since = since;
            this.runs = runs;
        }
    }

    /** A command-line run a chat launched (another agent it orchestrates). */
    static final class Run {
        final String agent;
        final String title;
        final String state;
        // When it started working, in uptime seconds.
        final long since;

        Run(String agent, String title, String state, long since) {
            this.agent = agent;
            this.title = title;
            this.state = state;
            this.since = since;
        }
    }

    private static volatile Chat[] chats = new Chat[0];

    static void publishChats(Chat[] fresh) {
        chats = fresh;
    }

    static Chat[] chats() {
        return chats;
    }

    /** An app the "Cerrar…" menu can close on the PC, with what it uses. */
    static final class Task {
        final String id;
        final String label;
        // The icon's version on the PC; "" when it has none.
        final String icon;
        final long memory;
        final double cpu;
        // Running without a window (Chrome after its last window, an app in the tray).
        final boolean background;
        // Set here once the PC was asked to end it.
        volatile boolean closing;
        volatile android.graphics.Bitmap bitmap;

        Task(String id, String label, String icon, long memory, double cpu, boolean background) {
            this.id = id;
            this.label = label;
            this.icon = icon;
            this.memory = memory;
            this.cpu = cpu;
            this.background = background;
        }
    }

    // null until the PC answers the first time the menu opens.
    private static volatile Task[] tasks;

    static void publishTasks(Task[] fresh) {
        tasks = fresh;
    }

    static Task[] tasks() {
        return tasks;
    }

    private static final Card[] NO_CARDS = new Card[0];
    private static volatile Card[] cards = NO_CARDS;
    private static volatile boolean away;
    // Cards answered here, hidden until the PC stops listing them.
    private static final java.util.HashMap<String, Long> answered = new java.util.HashMap<>();
    // A short message at the bottom ("No encontré la ventana del chat").
    private static volatile String flash;
    private static volatile long flashUntil;

    static synchronized void publishCards(Card[] fresh, boolean isAway) {
        long now = android.os.SystemClock.uptimeMillis();
        java.util.Iterator<java.util.Map.Entry<String, Long>> it = answered.entrySet().iterator();
        while (it.hasNext()) {
            if (now - it.next().getValue() > 15000) {
                it.remove();
            }
        }
        java.util.ArrayList<Card> shown = new java.util.ArrayList<>();
        for (Card card : fresh) {
            if (!answered.containsKey(card.id)) {
                shown.add(card);
            }
        }
        cards = shown.isEmpty() ? NO_CARDS : shown.toArray(new Card[0]);
        away = isAway;
    }

    static synchronized void answered(String id) {
        answered.put(id, android.os.SystemClock.uptimeMillis());
        java.util.ArrayList<Card> shown = new java.util.ArrayList<>();
        for (Card card : cards) {
            if (!card.id.equals(id)) {
                shown.add(card);
            }
        }
        cards = shown.isEmpty() ? NO_CARDS : shown.toArray(new Card[0]);
    }

    /** The answer did not reach the PC: show the card again on the next poll. */
    static synchronized void restore(String id) {
        answered.remove(id);
    }

    static synchronized void clearCards() {
        cards = NO_CARDS;
    }

    static Card[] cards() {
        return cards;
    }

    static Card topCard() {
        Card[] now = cards;
        return now.length == 0 ? null : now[0];
    }

    static boolean away() {
        return away;
    }

    static void flash(String text) {
        flash = text;
        flashUntil = android.os.SystemClock.uptimeMillis() + 3000;
    }

    static String flashText() {
        return android.os.SystemClock.uptimeMillis() < flashUntil ? flash : null;
    }

    private static volatile Shot current = new Shot(
            "idle", "unknown", "Disponible", "Preparado para recibir una tarea.", new Ring[0],
            "", "", new Quota[0]);
    // The service and the view access the notice on the main thread.
    private static Notice notice;

    static Shot get() {
        return current;
    }

    static void showNotice(Notice currentNotice) {
        notice = currentNotice;
    }

    static Notice getNotice() {
        return notice;
    }

    static void publish(String state, String battery, String title, String detail, Ring[] rings,
                        String quotaApp, String quotaAgent, Quota[] others) {
        if (state == null || state.length() == 0) {
            state = "idle";
        }
        if (battery == null || battery.length() == 0) {
            battery = "unknown";
        }
        if ("empty".equals(battery) && "work".equals(state)) {
            state = "idle";
        }
        if (title == null || title.length() == 0) {
            title = "Disponible";
        }
        if (detail == null) {
            detail = "";
        }
        current = new Shot(state, battery, title, detail, rings, quotaApp, quotaAgent, others);
    }

    static void offline() {
        Shot prev = current;
        if ("offline".equals(prev.state)) {
            return;
        }
        current = new Shot("offline", "unknown", "Desconectado", "Sin conexión con el agente.", new Ring[0],
                "", "", new Quota[0]);
        clearCards();
    }

    private PetModel() {
    }
}
