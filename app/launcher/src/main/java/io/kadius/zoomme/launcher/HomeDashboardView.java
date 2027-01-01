package io.kadius.zoomme.launcher;

import android.app.Dialog;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Handler;
import android.view.Gravity;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import java.io.IOException;
import java.io.InputStream;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.Properties;
import java.util.concurrent.ExecutorService;
import org.json.JSONArray;
import org.json.JSONObject;

final class HomeDashboardView extends LinearLayout {
    private static final int BG = Color.rgb(16, 23, 28);
    private static final int PANEL = Color.rgb(27, 38, 44);
    private static final int EDGE = Color.rgb(49, 65, 73);
    private static final int TEXT = Color.rgb(240, 242, 238);
    private static final int MUTED = Color.rgb(158, 177, 181);
    private static final int MINT = Color.rgb(143, 226, 189);

    private final GatewayClient client;
    private final Handler handler;
    private final ExecutorService worker;
    private final Runnable dialogChanged;
    private final JSONArray views;
    private final LinearLayout tabs;
    private final LinearLayout content;
    private final ScrollView scroll;
    private final Properties icons = new Properties();
    private Typeface iconFont;
    private Dialog graphDialog;
    private boolean closed;
    private boolean lightRequestPending;
    private final List<LightIndicator> visibleLights = new ArrayList<LightIndicator>();

    HomeDashboardView(Context context, JSONObject dashboard, GatewayClient client, Handler handler,
                      ExecutorService worker, Runnable dialogChanged) {
        super(context);
        setOrientation(VERTICAL);
        this.client = client;
        this.handler = handler;
        this.worker = worker;
        this.dialogChanged = dialogChanged;
        JSONArray layout = dashboard.optJSONArray("views");
        views = layout == null ? new JSONArray() : layout;

        tabs = horizontal();
        if (views.length() > 1) {
            ScrollView.LayoutParams params = new ScrollView.LayoutParams(-1, dp(43));
            android.widget.HorizontalScrollView bar = new android.widget.HorizontalScrollView(context);
            bar.setHorizontalScrollBarEnabled(false);
            bar.addView(tabs, new FrameLayout.LayoutParams(-2, -1));
            addView(bar, params);
        }
        scroll = new ScrollView(context);
        addView(scroll, new LayoutParams(-1, 0, 1));
        content = vertical();
        scroll.addView(content, new ScrollView.LayoutParams(-1, -2));

        int start = 0;
        for (int i = 0; i < views.length(); i++) {
            JSONObject view = views.optJSONObject(i);
            if (view != null && dashboard.optString("start").equals(view.optString("path"))) start = i;
        }
        select(start);
    }

    private void select(final int index) {
        tabs.removeAllViews();
        content.removeAllViews();
        visibleLights.clear();
        scroll.scrollTo(0, 0);
        JSONObject selected = views.optJSONObject(index);
        if (selected == null) {
            content.addView(text("Brak obsługiwanych kart", 20, MUTED));
            return;
        }
        for (int i = 0; i < views.length() && views.length() > 1; i++) {
            final int destination = i;
            JSONObject tab = views.optJSONObject(i);
            if (tab == null) continue;
            TextView title = text(tab.optString("title"), 19, i == index ? MINT : TEXT);
            title.setGravity(Gravity.CENTER);
            title.setPadding(dp(18), 0, dp(18), 0);
            title.setBackground(cardBackground(i == index ? EDGE : PANEL));
            LayoutParams params = new LayoutParams(-2, -1);
            params.rightMargin = dp(8);
            tabs.addView(title, params);
            title.setOnClickListener(v -> select(destination));
            title.setSelected(i == index);
        }
        JSONArray cards = selected.optJSONArray("cards");
        if (cards == null) return;
        for (int i = 0; i < cards.length(); i++) {
            JSONObject card = cards.optJSONObject(i);
            if (card == null) continue;
            View child = card(card);
            LayoutParams params = new LayoutParams(-1, "history-graph".equals(card.optString("type")) ? dp(260) : -2);
            params.topMargin = dp(10);
            content.addView(child, params);
        }
    }

    private View card(JSONObject card) {
        String kind = card.optString("type");
        if ("grid".equals(kind)) return grid(card);
        if ("history-graph".equals(kind)) {
            LinearLayout body = graph(card, card.optInt("hours", 24));
            body.setOnClickListener(v -> showGraph(card, card.optInt("hours", 24)));
            return body;
        }
        if ("button".equals(kind)) return light(card);
        return reading(card);
    }

    private LinearLayout grid(JSONObject config) {
        LinearLayout grid = vertical();
        String title = config.optString("title");
        if (!title.isEmpty()) grid.addView(text(title, 18, TEXT));
        JSONArray values = config.optJSONArray("cards");
        if (values == null) return grid;
        int columns = Math.max(1, Math.min(4, config.optInt("columns", 3)));
        for (int first = 0; first < values.length(); first += columns) {
            LinearLayout row = horizontal();
            LayoutParams rowParams = new LayoutParams(-1, -2);
            rowParams.topMargin = dp(first == 0 ? 2 : 10);
            grid.addView(row, rowParams);
            for (int i = 0; i < columns; i++) {
                JSONObject cell = values.optJSONObject(first + i);
                FrameLayout slot = new GridCell(getContext(), config.optBoolean("square", true));
                LayoutParams params = new LayoutParams(0, -2, 1);
                if (i > 0) params.leftMargin = dp(10);
                row.addView(slot, params);
                if (cell != null) slot.addView(card(cell), new FrameLayout.LayoutParams(-1, -1));
            }
        }
        return grid;
    }

    private LinearLayout reading(final JSONObject config) {
        LinearLayout tile = surface();
        tile.setGravity(Gravity.CENTER_VERTICAL);
        TextView name = text(config.optString("label"), 19, TEXT);
        name.setMaxLines(2);
        tile.addView(name);
        String value = config.optString("value");
        String unit = config.optString("unit");
        if ("unknown".equals(value) || "unavailable".equals(value)) {
            value = "—";
            unit = "";
        }
        TextView number = text(unit.isEmpty() ? value : value + " " + unit, 32, MINT);
        number.setSingleLine(true);
        tile.addView(number);
        if (config.optBoolean("history")) {
            tile.setOnClickListener(v -> showGraph(config, 24));
        }
        return tile;
    }

    private LinearLayout light(final JSONObject config) {
        LinearLayout tile = surface();
        tile.setGravity(Gravity.CENTER);
        final TextView name = text(config.optString("label"), 20, TEXT);
        name.setGravity(Gravity.CENTER);
        IconView iconView = null;
        if (config.optBoolean("show_icon", true)) {
            iconView = new IconView(getContext(), icon(config.optString("icon")));
            tile.addView(iconView, new LayoutParams(dp(42), dp(42)));
        }
        if (config.optBoolean("show_name", true)) tile.addView(name);
        TextView status = text("", 15, MUTED);
        status.setGravity(Gravity.CENTER);
        tile.addView(status);
        final String action = config.optString("action");
        final LightIndicator indicator = new LightIndicator(tile, config, name, iconView, status);
        visibleLights.add(indicator);
        indicator.update(config.optString("value"));
        if (!action.isEmpty()) {
            tile.setOnClickListener(v -> {
                if (lightRequestPending || !tile.isEnabled()) return;
                lightRequestPending = true;
                indicator.status.setText("Wysyłanie…");
                final String requested = "toggle".equals(action)
                        ? ("on".equals(config.optString("value")) ? "turn_off" : "turn_on") : action;
                worker.execute(() -> {
                    String value = null;
                    try {
                        value = client.homeLight(config.optString("entity"), requested);
                    } catch (Exception error) {
                        android.util.Log.w("Ramka", "Light request failed", error);
                    }
                    final String state = value;
                    handler.post(() -> {
                        lightRequestPending = false;
                        if (closed) return;
                        if (state == null) {
                            indicator.status.setText("Brak potwierdzenia");
                            Toast.makeText(getContext(), "Nie udało się potwierdzić stanu światła.", Toast.LENGTH_SHORT).show();
                        } else {
                            String entity = config.optString("entity");
                            updateLightValues(entity, state);
                            for (LightIndicator current : visibleLights) {
                                if (entity.equals(current.config.optString("entity"))) current.update(state);
                            }
                        }
                    });
                });
            });
        }
        return tile;
    }

    private void updateLightValues(String entity, String state) {
        for (int i = 0; i < views.length(); i++) {
            JSONObject view = views.optJSONObject(i);
            if (view != null) updateLightValues(view.optJSONArray("cards"), entity, state);
        }
    }

    private void updateLightValues(JSONArray cards, String entity, String state) {
        if (cards == null) return;
        for (int i = 0; i < cards.length(); i++) {
            JSONObject card = cards.optJSONObject(i);
            if (card == null) continue;
            if ("grid".equals(card.optString("type"))) updateLightValues(card.optJSONArray("cards"), entity, state);
            if ("button".equals(card.optString("type")) && entity.equals(card.optString("entity"))) {
                try { card.put("value", state); } catch (org.json.JSONException ignored) { }
            }
        }
    }

    private final class LightIndicator {
        private final View tile;
        private final JSONObject config;
        private final TextView name;
        private final IconView icon;
        private final TextView status;

        LightIndicator(View tile, JSONObject config, TextView name, IconView icon, TextView status) {
            this.tile = tile;
            this.config = config;
            this.name = name;
            this.icon = icon;
            this.status = status;
        }

        void update(String state) {
            boolean on = "on".equals(state);
            boolean available = on || "off".equals(state);
            String label = available ? (on ? "Włączone" : "Wyłączone") : "Niedostępne";
            name.setTextColor(on ? MINT : TEXT);
            if (icon != null) icon.setActive(on);
            status.setTextColor(on ? MINT : MUTED);
            status.setText(label);
            tile.setEnabled(available && !config.optString("action").isEmpty());
            tile.setContentDescription(config.optString("label") + " — " + label);
        }
    }

    private final class IconView extends View {
        private final String glyph;
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

        IconView(Context context, String glyph) {
            super(context);
            this.glyph = glyph;
            paint.setTypeface(iconFont);
            paint.setTextSize(dp(35));
            paint.setTextAlign(Paint.Align.CENTER);
            paint.setColor(TEXT);
            setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
        }

        void setActive(boolean on) {
            paint.setColor(on ? MINT : TEXT);
            invalidate();
        }

        @Override protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            canvas.drawText(glyph, getWidth() / 2f, (getHeight() - paint.ascent() - paint.descent()) / 2f, paint);
        }
    }

    private String icon(String identifier) {
        if (iconFont == null) {
            try {
                iconFont = Typeface.createFromAsset(getContext().getAssets(), "mdi/icons.ttf");
                try (InputStream stream = getContext().getAssets().open("mdi/icons.properties")) {
                    icons.load(stream);
                }
            } catch (IOException | RuntimeException ignored) {
                return "●";
            }
        }
        String name = identifier.startsWith("mdi:") ? identifier.substring(4) : "lightbulb";
        return new String(Character.toChars(Integer.parseInt(
                icons.getProperty(name, icons.getProperty("lightbulb", "25cf")), 16)));
    }

    private LinearLayout graph(JSONObject card, final int hours) {
        LinearLayout surface = surface();
        surface.addView(text(card.optString("label"), 22, TEXT));
        final TextView info = text("Odczyt historii…", 16, MUTED);
        surface.addView(info);
        final Chart plot = new Chart(getContext(), card.optString("unit"));
        surface.addView(plot, new LayoutParams(-1, 0, 1));
        worker.execute(() -> {
            JSONObject history = null;
            try {
                history = client.homeHistory(card.optString("entity"), hours);
            } catch (Exception ignored) {
                // A failed history read only affects this chart.
            }
            final JSONObject result = history;
            handler.post(() -> {
                if (closed) return;
                JSONArray points = result == null ? null : result.optJSONArray("points");
                if (points == null || points.length() == 0) {
                    info.setText("Brak danych historycznych");
                } else {
                    info.setText("Ostatnie " + hours + " h");
                    plot.setHistory(result);
                }
            });
        });
        return surface;
    }

    private void showGraph(JSONObject config, int hours) {
        if (graphDialog != null) return;
        final Dialog dialog = new Dialog(getContext(), android.R.style.Theme_Holo_NoActionBar_Fullscreen);
        graphDialog = dialog;
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
        LinearLayout screen = vertical();
        screen.setPadding(dp(24), dp(12), dp(24), dp(12));
        screen.setBackgroundColor(BG);
        TextView back = text("← Wróć do widoku", 20, TEXT);
        back.setGravity(Gravity.CENTER);
        back.setBackground(cardBackground(PANEL));
        back.setOnClickListener(v -> dialog.dismiss());
        screen.addView(back, new LayoutParams(dp(215), dp(44)));
        LayoutParams plot = new LayoutParams(-1, 0, 1);
        plot.topMargin = dp(10);
        screen.addView(graph(config, hours), plot);
        dialog.setContentView(screen);
        dialog.setOnDismissListener(d -> {
            graphDialog = null;
            dialogChanged.run();
        });
        dialog.show();
        Window window = dialog.getWindow();
        if (window != null) {
            window.setFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN, WindowManager.LayoutParams.FLAG_FULLSCREEN);
            window.setLayout(-1, -1);
        }
        dialogChanged.run();
    }

    boolean showingGraph() { return graphDialog != null; }

    void dispose() {
        closed = true;
        if (graphDialog != null) graphDialog.dismiss();
    }

    private LinearLayout surface() {
        LinearLayout layout = vertical();
        layout.setMinimumHeight(dp(104));
        layout.setPadding(dp(14), dp(8), dp(14), dp(8));
        layout.setBackground(cardBackground(PANEL));
        return layout;
    }

    private GradientDrawable cardBackground(int color) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(color);
        shape.setCornerRadius(dp(11));
        shape.setStroke(dp(1), EDGE);
        return shape;
    }

    private TextView text(String label, int size, int color) {
        TextView view = new TextView(getContext());
        view.setText(label);
        view.setTextSize(size);
        view.setTextColor(color);
        return view;
    }

    private LinearLayout vertical() {
        LinearLayout row = new LinearLayout(getContext());
        row.setOrientation(VERTICAL);
        return row;
    }

    private LinearLayout horizontal() {
        LinearLayout row = new LinearLayout(getContext());
        row.setOrientation(HORIZONTAL);
        return row;
    }

    private int dp(float value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private final class GridCell extends FrameLayout {
        private final boolean square;

        GridCell(Context context, boolean square) {
            super(context);
            this.square = square;
        }

        @Override protected void onMeasure(int width, int height) {
            int fixed = square ? Math.max(dp(104), MeasureSpec.getSize(width)) : dp(118);
            super.onMeasure(width, MeasureSpec.makeMeasureSpec(fixed, MeasureSpec.EXACTLY));
        }
    }

    private final class Chart extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Path path = new Path();
        private final String unit;
        private JSONArray points = new JSONArray();
        private long start;
        private long end;

        Chart(Context context, String unit) {
            super(context);
            this.unit = unit;
        }

        void setHistory(JSONObject result) {
            points = result.optJSONArray("points");
            start = result.optLong("start");
            end = result.optLong("end");
            setContentDescription("Wykres, liczba punktów: " + points.length());
            invalidate();
        }

        @Override protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            if (points.length() == 0 || end <= start) return;
            double low = Double.POSITIVE_INFINITY;
            double high = Double.NEGATIVE_INFINITY;
            for (int i = 0; i < points.length(); i++) {
                double value = points.optJSONArray(i).optDouble(1);
                if (Double.isNaN(value)) continue;
                low = Math.min(low, value);
                high = Math.max(high, value);
            }
            if (Double.isInfinite(low)) return;
            double padding = Math.max(0.4, (high - low) * 0.1);
            low -= padding;
            high += padding;
            paint.setStyle(Paint.Style.FILL);
            paint.setTextSize(dp(14));
            float left = dp(54), right = getWidth() - dp(14);
            float top = dp(12), bottom = getHeight() - dp(24);
            if (right <= left || top >= bottom) return;
            for (int i = 0; i < 4; i++) {
                float y = top + (bottom - top) * i / 3;
                paint.setColor(EDGE);
                canvas.drawLine(left, y, right, y, paint);
                paint.setColor(MUTED);
                String label = String.format(Locale.getDefault(), "%.1f%s", high - (high - low) * i / 3, unit);
                canvas.drawText(label, 0, y + dp(5), paint);
            }
            SimpleDateFormat time = new SimpleDateFormat("HH:mm", Locale.getDefault());
            canvas.drawText(time.format(new Date(start * 1000)), left, bottom + dp(19), paint);
            paint.setTextAlign(Paint.Align.RIGHT);
            canvas.drawText(time.format(new Date(end * 1000)), right, bottom + dp(19), paint);
            paint.setTextAlign(Paint.Align.LEFT);
            path.reset();
            boolean drawLine = false;
            for (int i = 0; i < points.length(); i++) {
                JSONArray point = points.optJSONArray(i);
                if (point.isNull(1)) {
                    drawLine = false;
                    continue;
                }
                float x = left + (right - left) * (point.optLong(0) - start) / (end - start);
                float y = (float) (bottom - (bottom - top) * (point.optDouble(1) - low) / (high - low));
                if (drawLine) path.lineTo(x, y); else path.moveTo(x, y);
                drawLine = true;
            }
            paint.setColor(MINT);
            paint.setStrokeWidth(dp(2));
            paint.setStyle(Paint.Style.STROKE);
            canvas.drawPath(path, paint);
        }
    }
}
