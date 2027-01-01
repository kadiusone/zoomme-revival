package io.kadius.zoomme.launcher;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.SharedPreferences;
import android.text.InputType;
import android.widget.EditText;
import android.content.ComponentName;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.BitmapDrawable;
import android.media.ExifInterface;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.provider.Settings;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.HashSet;
import android.widget.TextView;
import android.widget.Toast;
import java.io.File;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONObject;

public final class MainActivity extends Activity {
    private static final int BG = Color.rgb(16, 23, 28), PANEL = Color.rgb(27, 38, 44), EDGE = Color.rgb(49, 65, 73);
    private static final int TEXT = Color.rgb(240, 242, 238), MUTED = Color.rgb(158, 177, 181), MINT = Color.rgb(143, 226, 189);
    private static final int INSTALL_UPDATE = 1;
    private final Handler handler = new Handler();
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private SlideQueue slideQueue;
    private final HashSet<String> unavailablePhotos = new HashSet<String>();
    private boolean showingPhotos, active, loading, remoteMode;
    private GatewayClient gateway;
    private long refreshedAt;
    private int generation;
    private static final String PREF_ORDER = "slideshow_order";
    private static final String ORDER_SEQUENTIAL = "sequential";
    private static final String ORDER_SHUFFLE = "shuffle";
    private ImageView image;
    private ImageView photoBackdrop;
    private TextView photoFitControl;
    private boolean fitRemotePhoto;
    private FrameLayout photoRoot;
    private LinearLayout homePanel;
    private HomeDashboardView dashboardView;
    private boolean photoNavigationHidden;
    private boolean nightMode;
    private boolean scheduleDialogOpen;
    private boolean updateDialogOpen;
    private boolean checkingRemote;
    private TextView photoStatus;
    private LinearLayout photoControls;
    private Bitmap displayed;
    private Bitmap backdropBitmap;
    private TextView homeClock, homeDate;
    private final Runnable tick = new Runnable() {
        public void run() {
            if (active && !showingPhotos) {
                refreshClock();
                handler.postDelayed(this, 1000);
            }
        }
    };
    private final Runnable advance = new Runnable() {
        public void run() {
            if (!active || !showingPhotos || loading) {
                return;
            }
            if (remoteMode && (slideQueue.isEmpty()
                    || android.os.SystemClock.elapsedRealtime() - refreshedAt > 60000)) {
                loadRemote(true);
                return;
            }
            showNextAvailablePhoto();
        }
    };
    private final Runnable returnToSlideshow = new Runnable() {
        public void run() {
            closeHomePanel(false);
        }
    };
    private final Runnable syncSettings = new Runnable() {
        public void run() {
            fetchRemoteSettings();
        }
    };

    @Override
    public void onCreate(Bundle b) {
        super.onCreate(b);
        clearInstalledUpdate();
        ScreenSchedule.arm(this);
        getWindow().getDecorView().setOnSystemUiVisibilityChangeListener(
            new View.OnSystemUiVisibilityChangeListener() {
                public void onSystemUiVisibilityChange(int visibility) {
                    boolean hidden = (visibility & View.SYSTEM_UI_FLAG_HIDE_NAVIGATION) != 0;
                    boolean revealed = photoNavigationHidden && !hidden;
                    photoNavigationHidden = hidden;
                    if (showingPhotos && remoteMode && homePanel == null && photoControls.getVisibility() == View.GONE
                            && revealed) {
                        openHomePanel();
                    }
                }
            });
        if (prefs().getString("endpoint", "").isEmpty()) {
            showHome();
        } else {
            openRemote();
        }
        applyScreenSchedule();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (ScreenSchedule.APPLY.equals(intent.getAction())) {
            applyScreenSchedule();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        active = true;
        applyScreenSchedule();
        if (homePanel != null) {
            resetPanelIdle();
        } else if (showingPhotos && !loading) {
            scheduleAdvance();
        } else if (!showingPhotos) {
            startClock();
        }
        handler.post(syncSettings);
    }

    @Override
    protected void onPause() {
        super.onPause();
        active = false;
        handler.removeCallbacks(advance);
        handler.removeCallbacks(tick);
        handler.removeCallbacks(returnToSlideshow);
        handler.removeCallbacks(syncSettings);
    }

    @Override
    protected void onDestroy() {
        generation++;
        handler.removeCallbacksAndMessages(null);
        worker.shutdownNow();
        releasePhoto();
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (homePanel != null) {
            closeHomePanel(false);
        } else if (showingPhotos) {
            showHome();
        }
    }

    @Override
    public boolean dispatchTouchEvent(MotionEvent event) {
        if (homePanel != null && event.getActionMasked() == MotionEvent.ACTION_DOWN) {
            resetPanelIdle();
        }
        return super.dispatchTouchEvent(event);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == INSTALL_UPDATE) {
            RemoteManagement.clearPackage(this);
            prefs().edit().remove("pending_update_version").apply();
        }
    }

    private void clearInstalledUpdate() {
        int pending = prefs().getInt("pending_update_version", 0);
        try {
            if (pending > 0 && RemoteManagement.installedVersion(this) >= pending) {
                RemoteManagement.clearPackage(this);
                prefs().edit().remove("pending_update_version").apply();
            }
        } catch (Exception ignored) {
        }
    }

    private int dp(float v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private GradientDrawable shape(int color, int edge, int radius) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(color);
        d.setCornerRadius(dp(radius));
        if (edge != 0) {
            d.setStroke(dp(1), edge);
        }
        return d;
    }

    private TextView text(String value, int size, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(value);
        t.setTextSize(size);
        t.setTextColor(color);
        t.setTypeface(Typeface.create("sans-serif", bold ? Typeface.BOLD : Typeface.NORMAL));
        return t;
    }

    private LinearLayout vertical() {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        return l;
    }

    private LinearLayout horizontal() {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.HORIZONTAL);
        l.setGravity(Gravity.CENTER_VERTICAL);
        return l;
    }

    private void spacer(LinearLayout l, int h) {
        l.addView(new View(this), new LinearLayout.LayoutParams(1, dp(h)));
    }

    private void action(LinearLayout parent, String title, String subtitle, final Runnable task, boolean primary) {
        LinearLayout tile = vertical();
        tile.setGravity(Gravity.CENTER_VERTICAL);
        tile.setPadding(dp(20), dp(10), dp(20), dp(10));
        tile.setBackgroundDrawable(shape(primary ? Color.rgb(35, 67, 59) : PANEL, primary ? Color.rgb(73, 125, 108) : EDGE, 14));
        TextView main = text(title, 23, primary ? MINT : TEXT, true);
        tile.addView(main);
        TextView desc = text(subtitle, 15, MUTED, false);
        tile.addView(desc);
        tile.setClickable(true);
        tile.setFocusable(true);
        tile.setContentDescription(title);
        tile.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                task.run();
            }
        });
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, dp(78));
        lp.bottomMargin = dp(8);
        parent.addView(tile, lp);
    }

    private void showHome() {
        showingPhotos = false;
        generation++;
        loading = false;
        handler.removeCallbacks(advance);
        releasePhoto();
        getWindow().getDecorView().setSystemUiVisibility(0);
        LinearLayout root = vertical();
        root.setPadding(dp(40), dp(30), dp(40), dp(28));
        root.setBackgroundColor(BG);
        LinearLayout header = horizontal();
        header.addView(text("ZOOM.ME REVIVAL", 20, MINT, true), new LinearLayout.LayoutParams(0, -2, 1));
        TextView local = text("TRYB LOKALNY", 14, MUTED, true);
        header.addView(local);
        root.addView(header);
        spacer(root, 24);
        LinearLayout body = horizontal();
        body.setGravity(Gravity.CENTER_VERTICAL);
        root.addView(body, new LinearLayout.LayoutParams(-1, 0, 1));
        LinearLayout left = vertical();
        left.setGravity(Gravity.CENTER_VERTICAL);
        left.setPadding(0, 0, dp(22), 0);
        body.addView(left, new LinearLayout.LayoutParams(0, -1, 1.08f));
        homeClock = text("--:--", 106, TEXT, false);
        homeClock.setTypeface(Typeface.create("sans-serif-light", 0));
        homeClock.setIncludeFontPadding(false);
        left.addView(homeClock);
        homeDate = text("", 25, MUTED, false);
        left.addView(homeDate);
        LinearLayout right = vertical();
        right.setGravity(Gravity.CENTER_VERTICAL);
        body.addView(right, new LinearLayout.LayoutParams(0, -1, 1f));
        action(right, "Zdjęcia", "Pokaz zdjęć zapisanych w ramce", new Runnable() {
            public void run() {
                openPhotos();
            }
        }, true);
        action(right, "Immich", "Album sieciowy i tryb offline", new Runnable() {
            public void run() {
                remoteMenu();
            }
        }, false);
        action(right, "Ustawienia", "Harmonogram ekranu, Wi-Fi i Android", new Runnable() {
            public void run() {
                showSettings();
            }
        }, false);
        action(right, "Oryginalny Zoom.me", "Uruchom fabryczny interfejs", new Runnable() {
            public void run() {
                Intent i = new Intent();
                i.setComponent(new ComponentName("me.zoom.receiver", "me.zoom.receiver.activities.LauncherActivity"));
                launch(i);
            }
        }, false);
        LinearLayout foot = horizontal();
        foot.addView(text("ZM7WIFI  •  Android 4.2.2", 14, MUTED, false), new LinearLayout.LayoutParams(0, -2, 1));
        foot.addView(text(versionLabel(), 14, MUTED, false));
        root.addView(foot);
        setContentView(root);
        startClock();
    }

    private void startClock() {
        handler.removeCallbacks(tick);
        refreshClock();
        if (active && !nightMode && !showingPhotos) {
            handler.postDelayed(tick, 1000);
        }
    }

    private void refreshClock() {
        if (homeClock == null || homeDate == null) {
            return;
        }
        Date now = new Date();
        if (now.getTime() < 1577836800000L) {
            homeClock.setText("--:--");
            homeDate.setText("Zegar niesynchronizowany");
            return;
        }
        Locale pl = new Locale("pl", "PL");
        homeClock.setText(new SimpleDateFormat("HH:mm", pl).format(now));
        homeDate.setText(new SimpleDateFormat("EEEE, d MMMM", pl).format(now));
    }

    private void launch(Intent i) {
        try {
            startActivity(i);
        } catch (Exception e) {
            Toast.makeText(this, "Nie można uruchomić aplikacji", Toast.LENGTH_SHORT).show();
        }
    }

    private void showSettings() {
        new AlertDialog.Builder(this).setTitle("Ustawienia")
            .setItems(new String[]{"Harmonogram ekranu", "Opcje pokazu", "Aktualizacje", "Ustawienia Androida"}, new DialogInterface.OnClickListener() {
                public void onClick(DialogInterface dialog, int item) {
                    if (item == 0) {
                        showScreenSchedule();
                    } else if (item == 1) {
                        showSlideshowOptions();
                    } else if (item == 2) {
                        showUpdates();
                    } else {
                        launch(new Intent(Settings.ACTION_SETTINGS));
                    }
                }
            }).show();
    }

    private String versionLabel() {
        try {
            return "v" + getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (Exception e) {
            return "";
        }
    }

    private void fetchRemoteSettings() {
        handler.removeCallbacks(syncSettings);
        if (!active) {
            return;
        }
        handler.postDelayed(syncSettings, 30000);
        if (checkingRemote || gateway == null) {
            return;
        }
        checkingRemote = true;
        final GatewayClient client = gateway;
        worker.execute(new Runnable() {
            public void run() {
                JSONObject result = null;
                try {
                    result = RemoteManagement.settings(client);
                } catch (Exception ignored) {
                }
                final JSONObject settings = result;
                handler.post(new Runnable() {
                    public void run() {
                        checkingRemote = false;
                        if (settings != null && gateway == client && !isFinishing()) {
                            try {
                                applyRemoteSettings(settings);
                            } catch (Exception ignored) {
                            }
                        }
                    }
                });
            }
        });
    }

    private void applyRemoteSettings(JSONObject data) throws Exception {
        long revision = data.getLong("revision");
        if (revision <= prefs().getLong("remote_revision", 0)) {
            return;
        }
        int sleep = settingValue(data, "sleep", 0, 1439);
        int wake = settingValue(data, "wake", 0, 1439);
        int slides = settingValue(data, "slides", 5, 120);
        int panel = settingValue(data, "panel", 10, 300);
        boolean enabled = data.getBoolean("enabled");
        boolean fit = data.getBoolean("fit");
        if (enabled && sleep == wake) {
            return;
        }
        if (!ScreenSchedule.settings(this).edit().putBoolean("enabled", enabled)
                .putInt("start", sleep).putInt("end", wake).commit()) {
            return;
        }
        if (!prefs().edit().putBoolean("fit_remote_photo", fit).putInt("slide_seconds", slides)
                .putInt("panel_idle_seconds", panel).putLong("remote_revision", revision).commit()) {
            return;
        }

        if (showingPhotos && remoteMode && fitRemotePhoto != fit) {
            fitRemotePhoto = fit;
            image.setScaleType(fit ? ImageView.ScaleType.FIT_CENTER : ImageView.ScaleType.CENTER_CROP);
            photoFitControl.setText(photoFitAction());
            updatePhotoBackdrop();
        }
        ScreenSchedule.arm(this);
        applyScreenSchedule();
        if (homePanel != null) {
            resetPanelIdle();
        } else if (!loading) {
            scheduleAdvance();
        }
    }

    private int settingValue(JSONObject data, String name, int min, int max) throws Exception {
        int value = data.getInt(name);
        if (value < min || value > max) {
            throw new IllegalArgumentException(name);
        }
        return value;
    }

    private void showUpdates() {
        if (gateway == null) {
            Toast.makeText(this, "Skonfiguruj połączenie z gatewayem.", Toast.LENGTH_SHORT).show();
            return;
        }
        updateDialogOpen = true;
        handler.removeCallbacks(returnToSlideshow);
        final GatewayClient client = gateway;
        final AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Aktualizacje • " + versionLabel())
            .setMessage("Sprawdzam dostępne wydania…")
            .setPositiveButton("Pobierz i zainstaluj", null)
            .setNegativeButton("Zamknij", null).create();
        dialog.setOnDismissListener(new DialogInterface.OnDismissListener() {
            public void onDismiss(DialogInterface ignored) {
                updateDialogOpen = false;
                if (homePanel != null) {
                    resetPanelIdle();
                }
            }
        });
        dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        dialog.show();
        dialog.getButton(DialogInterface.BUTTON_POSITIVE).setVisibility(View.GONE);

        worker.execute(new Runnable() {
            public void run() {
                JSONObject next = null;
                String message;
                try {
                    JSONObject release = RemoteManagement.release(client);
                    if (release.getInt("version_code") > RemoteManagement.installedVersion(MainActivity.this)) {
                        next = release;
                        message = "Dostępna wersja " + release.getString("version_name") + ".";
                    } else {
                        message = "Masz aktualną wersję " + versionLabel() + ".";
                    }
                } catch (Exception e) {
                    message = "HTTP 404".equals(e.getMessage()) ? "Brak opublikowanej aktualizacji."
                        : "Nie można zweryfikować aktualizacji.";
                }
                final JSONObject release = next;
                final String status = message;
                handler.post(new Runnable() {
                    public void run() {
                        if (!dialog.isShowing() || isFinishing()) {
                            return;
                        }
                        dialog.setMessage(status);
                        if (release == null) {
                            return;
                        }
                        View button = dialog.getButton(DialogInterface.BUTTON_POSITIVE);
                        button.setVisibility(View.VISIBLE);
                        button.setOnClickListener(new View.OnClickListener() {
                            public void onClick(View view) {
                                downloadUpdate(dialog, client, release);
                            }
                        });
                    }
                });
            }
        });
    }

    private void downloadUpdate(final AlertDialog dialog, final GatewayClient client, final JSONObject release) {
        dialog.getButton(DialogInterface.BUTTON_POSITIVE).setEnabled(false);
        dialog.setMessage("Pobieram i sprawdzam podpis APK…");
        worker.execute(new Runnable() {
            public void run() {
                File downloaded = null;
                try {
                    downloaded = RemoteManagement.download(MainActivity.this, client, release);
                } catch (Exception ignored) {
                }
                final File apk = downloaded;
                handler.post(new Runnable() {
                    public void run() {
                        if (!dialog.isShowing() || isFinishing()) {
                            return;
                        }
                        if (apk == null) {
                            dialog.setMessage("Aktualizacja nie przeszła weryfikacji lub pobieranie się nie udało.");
                            dialog.getButton(DialogInterface.BUTTON_POSITIVE).setEnabled(true);
                            return;
                        }
                        Intent install = new Intent(Intent.ACTION_VIEW);
                        install.setDataAndType(Uri.fromFile(apk), "application/vnd.android.package-archive");
                        install.setPackage("com.android.packageinstaller");
                        install.putExtra(Intent.EXTRA_RETURN_RESULT, true);
                        try {
                            prefs().edit().putInt("pending_update_version", release.getInt("version_code")).commit();
                            startActivityForResult(install, INSTALL_UPDATE);
                            dialog.dismiss();
                        } catch (Exception e) {
                            dialog.setMessage("Systemowy instalator jest niedostępny.");
                        }
                    }
                });
            }
        });
    }

    private void showScreenSchedule() {
        scheduleDialogOpen = true;
        handler.removeCallbacks(returnToSlideshow);
        new ScreenScheduleDialog(this).show(new Runnable() {
            public void run() {
                ScreenSchedule.arm(MainActivity.this);
                applyScreenSchedule();
            }
        }, new Runnable() {
            public void run() {
                scheduleDialogOpen = false;
                if (homePanel != null) {
                    resetPanelIdle();
                }
            }
        });
    }

    private void applyScreenSchedule() {
        boolean wasNight = nightMode;
        nightMode = ScreenSchedule.isNight(this);
        if (nightMode) {
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            handler.removeCallbacks(advance);
            handler.removeCallbacks(tick);
            if (homePanel != null && !scheduleDialogOpen) {
                closeHomePanel(false);
            }
        } else {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            if (wasNight && !prefs().getString("endpoint", "").isEmpty()) {
                openRemote();
            }
        }
    }

    private void openPhotos() {
        openPhotoView(false);
    }

    private void openPhotoView(boolean remote) {
        remoteMode = remote;
        showingPhotos = true;
        handler.removeCallbacks(tick);
        releasePhoto();
        slideQueue = new SlideQueue(android.os.SystemClock.elapsedRealtime());
        unavailablePhotos.clear();
        loadOrder();
        final int token = ++generation;
        loading = true;
        fitRemotePhoto = remote && prefs().getBoolean("fit_remote_photo", false);
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);
        photoRoot = root;
        photoBackdrop = null;
        if (remote) {
            photoBackdrop = new ImageView(this);
            photoBackdrop.setScaleType(ImageView.ScaleType.CENTER_CROP);
            photoBackdrop.setAlpha(0.60f);
            photoBackdrop.setVisibility(View.GONE);
            photoBackdrop.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            root.addView(photoBackdrop, new FrameLayout.LayoutParams(-1, -1));
        }
        image = new ImageView(this);
        image.setScaleType(remote && !fitRemotePhoto ? ImageView.ScaleType.CENTER_CROP : ImageView.ScaleType.FIT_CENTER);
        root.addView(image, new FrameLayout.LayoutParams(-1, -1));
        photoStatus = text("Wczytywanie zdjęć…", 22, TEXT, false);
        photoStatus.setGravity(Gravity.CENTER);
        root.addView(photoStatus, new FrameLayout.LayoutParams(-1, -1));
        photoControls = horizontal();
        photoControls.setPadding(dp(16), dp(10), dp(16), dp(10));
        photoControls.setBackgroundColor(0xB010171C);
        FrameLayout.LayoutParams cp = new FrameLayout.LayoutParams(-1, dp(64), Gravity.TOP);
        root.addView(photoControls, cp);
        control("‹  Menu", new Runnable() {
            public void run() {
                showHome();
            }
        });
        control("Poprzednie", new Runnable() {
            public void run() {
                if (!loading && slideQueue != null) {
                    slideQueue.previous();
                    showCurrent();
                }
            }
        });
        control("Następne  ›", new Runnable() {
            public void run() {
                if (!loading && slideQueue != null) {
                    showNextAvailablePhoto();
                }
            }
        });
        if (remote) {
            photoFitControl = control(photoFitAction(), new Runnable() {
                public void run() {
                    fitRemotePhoto = !fitRemotePhoto;
                    prefs().edit().putBoolean("fit_remote_photo", fitRemotePhoto).apply();
                    image.setScaleType(fitRemotePhoto ? ImageView.ScaleType.FIT_CENTER : ImageView.ScaleType.CENTER_CROP);
                    photoFitControl.setText(photoFitAction());
                    updatePhotoBackdrop();
                }
            });
        }
        image.setOnClickListener(new View.OnClickListener() {
            public void onClick(View view) {
                if (remoteMode) {
                    openHomePanel();
                } else {
                    setPhotoControlsVisible(photoControls.getVisibility() != View.VISIBLE);
                }
            }
        });
        setContentView(root);
        setPhotoControlsVisible(!remote);
        if (remote) {
            loadRemote(false);
            return;
        }
        worker.execute(new Runnable() {
            public void run() {
                final ArrayList<File> found = new ArrayList<File>();
                File base = Environment.getExternalStorageDirectory();
                collect(new File(base, "DCIM/ZOOM.ME"), found);
                collect(new File(base, "Pictures/ZoomMe"), found);
                Collections.sort(found);
                final ArrayList<String> paths = new ArrayList<String>();
                for (int i = 0; i < found.size(); i++) {
                    paths.add(found.get(i).getAbsolutePath());
                }
                handler.post(new Runnable() {
                    public void run() {
                        if (token != generation || !showingPhotos || remoteMode) {
                            return;
                        }
                        loading = false;
                        slideQueue.replaceItems(paths, false);
                        if (slideQueue.isEmpty()) {
                            photoStatus.setText("Brak zdjęć w DCIM/ZOOM.ME lub Pictures/ZoomMe");
                            photoStatus.setVisibility(View.VISIBLE);
                            scheduleAdvance();
                        } else {
                            photoStatus.setVisibility(View.GONE);
                            showCurrent();
                        }
                    }
                });
            }
        });
    }

    private void setPhotoControlsVisible(boolean visible) {
        photoControls.setVisibility(visible ? View.VISIBLE : View.GONE);
        if (remoteMode) {
            int flags = View.SYSTEM_UI_FLAG_LAYOUT_STABLE | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION;
            if (!visible) {
                flags |= View.SYSTEM_UI_FLAG_HIDE_NAVIGATION;
            }
            getWindow().getDecorView().setSystemUiVisibility(flags);
        }
    }

    private void openHomePanel() {
        if (homePanel != null) {
            return;
        }
        handler.removeCallbacks(advance);
        final LinearLayout panel = vertical();
        homePanel = panel;
        panel.setBackgroundColor(BG);
        panel.setPadding(dp(32), dp(18), dp(32), dp(18));
        panel.setClickable(true);

        LinearLayout header = horizontal();
        header.addView(text("Home Assistant", 24, TEXT, true), new LinearLayout.LayoutParams(0, -2, 1.25f));
        panelButton(header, "Harmonogram", new Runnable() {
            public void run() {
                showScreenSchedule();
            }
        });
        panelButton(header, "Aktualizacje", new Runnable() {
            public void run() {
                showUpdates();
            }
        });
        panelButton(header, "Opcje pokazu", new Runnable() {
            public void run() {
                showSlideshowOptions();
            }
        });
        panelButton(header, "Wróć do zdjęć", new Runnable() {
            public void run() {
                closeHomePanel(false);
            }
        });
        panel.addView(header, new LinearLayout.LayoutParams(-1, dp(52)));
        final LinearLayout cards = vertical();
        panel.addView(cards, new LinearLayout.LayoutParams(-1, 0, 1));
        final TextView status = text("Odczyt danych z Home Assistant…", 20, MUTED, false);
        status.setGravity(Gravity.CENTER);
        cards.addView(status, new LinearLayout.LayoutParams(-1, -1));

        photoControls.setVisibility(View.GONE);
        photoRoot.addView(panel, new FrameLayout.LayoutParams(-1, -1));
        getWindow().getDecorView().setSystemUiVisibility(0);
        resetPanelIdle();

        final GatewayClient client = gateway;
        worker.execute(new Runnable() {
            public void run() {
                JSONObject views = null;
                JSONArray tiles = null;
                JSONArray rooms = null;
                try {
                    views = client.homeViews();
                    if (views == null) tiles = client.homeDashboard();
                    if (views == null && tiles == null) rooms = client.homePanel();
                } catch (Exception ignored) {
                    // The status below is also used when the configured dashboard is unavailable.
                }
                final JSONObject dashboardViews = views;
                final JSONArray dashboardTiles = tiles;
                final JSONArray roomReadings = rooms;
                handler.post(new Runnable() {
                    public void run() {
                        if (homePanel != panel) return;
                        if (dashboardViews != null) {
                            cards.removeAllViews();
                            dashboardView = new HomeDashboardView(MainActivity.this, dashboardViews,
                                client, handler, worker, () -> resetPanelIdle());
                            cards.addView(dashboardView, new LinearLayout.LayoutParams(-1, -1));
                        } else if (dashboardTiles != null && dashboardTiles.length() > 0) {
                            showHomeTiles(cards, dashboardTiles);
                        } else if (roomReadings != null && roomReadings.length() > 0) {
                            showHomeRooms(cards, roomReadings);
                        } else if (dashboardTiles != null) {
                            status.setText("Dashboard Ramka nie ma obsługiwanych kafelków.");
                        } else {
                            status.setText("Dane z Home Assistant są chwilowo niedostępne.");
                        }
                    }
                });
            }
        });
    }

    private void showHomeTiles(LinearLayout cards, JSONArray tiles) {
        cards.removeAllViews();
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        cards.addView(scroll, new LinearLayout.LayoutParams(-1, -1));
        LinearLayout grid = vertical();
        scroll.addView(grid, new ScrollView.LayoutParams(-1, -2));

        for (int i = 0; i < tiles.length(); i += 2) {
            LinearLayout row = horizontal();
            LinearLayout.LayoutParams rowParams = new LinearLayout.LayoutParams(-1, dp(115));
            rowParams.topMargin = dp(12);
            grid.addView(row, rowParams);
            for (int j = i; j < Math.min(i + 2, tiles.length()); j++) {
                JSONObject tile = tiles.optJSONObject(j);
                if (tile == null) continue;
                LinearLayout card = vertical();
                card.setGravity(Gravity.CENTER_VERTICAL);
                card.setPadding(dp(18), dp(6), dp(18), dp(6));
                card.setBackgroundDrawable(shape(PANEL, EDGE, 14));
                TextView name = text(tile.optString("label"), 20, TEXT, true);
                name.setMaxLines(2);
                card.addView(name);
                String value = tile.optString("value");
                String unit = tile.optString("unit");
                if ("unknown".equals(value) || "unavailable".equals(value)) {
                    value = "—";
                    unit = "";
                }
                TextView reading = text(unit.isEmpty() ? value : value + " " + unit, 32, MINT, true);
                reading.setSingleLine(true);
                reading.setEllipsize(android.text.TextUtils.TruncateAt.END);
                card.addView(reading);
                LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, -1, 1);
                if (j > i) params.leftMargin = dp(12);
                row.addView(card, params);
            }
        }
    }

    private void panelButton(LinearLayout header, String label, final Runnable task) {
        TextView button = text(label, 17, TEXT, true);
        button.setGravity(Gravity.CENTER);
        button.setBackgroundDrawable(shape(PANEL, EDGE, 10));
        button.setOnClickListener(new View.OnClickListener() {
            public void onClick(View view) {
                task.run();
            }
        });
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, dp(44), 1);
        params.leftMargin = dp(10);
        header.addView(button, params);
    }

    private void showHomeRooms(LinearLayout cards, JSONArray rooms) {
        cards.removeAllViews();
        for (int i = 0; i < rooms.length(); i += 2) {
            LinearLayout row = horizontal();
            LinearLayout.LayoutParams rowParams = new LinearLayout.LayoutParams(-1, 0, 1);
            rowParams.topMargin = dp(12);
            cards.addView(row, rowParams);
            for (int j = i; j < Math.min(i + 2, rooms.length()); j++) {
                JSONObject room = rooms.optJSONObject(j);
                if (room == null) {
                    continue;
                }
                LinearLayout card = vertical();
                card.setGravity(Gravity.CENTER_VERTICAL);
                card.setPadding(dp(22), dp(8), dp(22), dp(8));
                card.setBackgroundDrawable(shape(PANEL, EDGE, 14));
                card.addView(text(room.optString("label"), 21, TEXT, true));
                card.addView(text(panelValue(room, "temperature", "%.1f °C"), 36, MINT, true));
                card.addView(text(panelValue(room, "humidity", "Wilgotność %.0f%%"), 17, MUTED, false));
                LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, -1, 1);
                if (j > i) {
                    params.leftMargin = dp(12);
                }
                row.addView(card, params);
            }
        }
    }

    private String panelValue(JSONObject room, String name, String format) {
        double value = room.optDouble(name);
        return Double.isNaN(value) ? "—" : String.format(new Locale("pl", "PL"), format, value);
    }

    private void resetPanelIdle() {
        handler.removeCallbacks(returnToSlideshow);
        if (homePanel != null && !scheduleDialogOpen && !updateDialogOpen
                && (dashboardView == null || !dashboardView.showingGraph())) {
            handler.postDelayed(returnToSlideshow, 1000L * prefs().getInt("panel_idle_seconds", 30));
        }
    }

    private void closeHomePanel(boolean showControls) {
        if (homePanel == null) {
            return;
        }
        handler.removeCallbacks(returnToSlideshow);
        photoRoot.removeView(homePanel);
        homePanel = null;
        if (dashboardView != null) {
            dashboardView.dispose();
            dashboardView = null;
        }
        setPhotoControlsVisible(showControls);
        if (!loading) {
            scheduleAdvance();
        }
    }

    private String photoFitAction() {
        return fitRemotePhoto ? "Wypełnij ekran" : "Całe zdjęcie";
    }

    private void updatePhotoBackdrop() {
        clearPhotoBackdrop();
        if (!fitRemotePhoto || displayed == null) {
            return;
        }

        int width = displayed.getWidth();
        int height = displayed.getHeight();
        float scale = Math.min(1f, 20f / Math.max(width, height));
        backdropBitmap = Bitmap.createScaledBitmap(displayed,
            Math.max(1, Math.round(width * scale)), Math.max(1, Math.round(height * scale)), true);
        BitmapDrawable backdrop = new BitmapDrawable(getResources(), backdropBitmap);
        backdrop.setFilterBitmap(true);
        photoBackdrop.setImageDrawable(backdrop);
        photoBackdrop.setVisibility(View.VISIBLE);
    }

    private void clearPhotoBackdrop() {
        if (photoBackdrop != null) {
            photoBackdrop.setImageDrawable(null);
            photoBackdrop.setVisibility(View.GONE);
        }
        if (backdropBitmap != null && backdropBitmap != displayed) {
            backdropBitmap.recycle();
        }
        backdropBitmap = null;
    }

    private SharedPreferences prefs() {
        return getSharedPreferences("immich", MODE_PRIVATE);
    }

    private int itemCount() {
        return slideQueue == null ? 0 : slideQueue.size();
    }

    private void remoteMenu() {
        if (prefs().getString("endpoint", "").isEmpty()) {
            configureRemote();
            return;
        }
        new AlertDialog.Builder(this).setTitle("Immich").setItems(new String[]{"Otwórz album", "Konfiguruj połączenie"},
            new DialogInterface.OnClickListener() {
                public void onClick(DialogInterface d, int which) {
                    if (which == 0) {
                        openRemote();
                    } else {
                        configureRemote();
                    }
                }
            }).setNegativeButton("Anuluj", null).show();
    }

    private void configureRemote() {
        LinearLayout box = vertical();
        box.setPadding(dp(20), dp(10), dp(20), dp(10));
        box.addView(text("Adres lokalnego gateway (nie Immich)", 17, TEXT, false));
        final EditText endpoint = new EditText(this);
        endpoint.setSingleLine(true);
        endpoint.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        endpoint.setHint("http://gateway.lan:8787");
        endpoint.setText(prefs().getString("endpoint", ""));
        box.addView(endpoint);
        box.addView(text("Token ramki", 17, TEXT, false));
        final EditText secret = new EditText(this);
        secret.setSingleLine(true);
        secret.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        secret.setText(prefs().getString("token", ""));
        box.addView(secret);
        new AlertDialog.Builder(this).setTitle("Połączenie z albumem").setView(box)
            .setPositiveButton("Zapisz", new DialogInterface.OnClickListener() {
                public void onClick(DialogInterface d, int w) {
                    try {
                        String url = endpoint.getText().toString().trim();
                        String key = secret.getText().toString().trim();
                        new GatewayClient(url, key, getFilesDir());
                        prefs().edit().putString("endpoint", url).putString("token", key).commit();
                        openRemote();
                    } catch (Exception e) {
                        Toast.makeText(MainActivity.this, "Sprawdź adres i token ramki", Toast.LENGTH_LONG).show();
                    }
                }
            }).setNegativeButton("Anuluj", null).show();
    }

    private void openRemote() {
        try {
            gateway = new GatewayClient(prefs().getString("endpoint", ""), prefs().getString("token", ""), getFilesDir());
            openPhotoView(true);
        } catch (Exception e) {
            Toast.makeText(this, "Skonfiguruj połączenie z Immich", Toast.LENGTH_SHORT).show();
            showHome();
        }
    }

    private void loadRemote(final boolean advanceAfterRefresh) {
        final GatewayClient client = gateway;
        final int token = generation;
        loading = true;
        worker.execute(new Runnable() {
            public void run() {
                ArrayList<String> items;
                boolean refreshOk;
                try {
                    items = client.refresh();
                    refreshOk = true;
                } catch (Exception e) {
                    items = client.offline();
                    refreshOk = false;
                }
                final ArrayList<String> found = items;
                final boolean ok = refreshOk;
                handler.post(new Runnable() {
                    public void run() {
                        if (token != generation || !showingPhotos || !remoteMode) {
                            return;
                        }
                        String before = slideQueue.currentId();
                        String current = slideQueue.replaceItems(found, true);
                        unavailablePhotos.clear();
                        refreshedAt = android.os.SystemClock.elapsedRealtime();
                        loading = false;
                        if (current == null) {
                            releasePhoto();
                            photoStatus.setText(ok ? "Album jest pusty."
                                    : "Brak połączenia z gateway i pusty cache.");
                            photoStatus.setVisibility(View.VISIBLE);
                            scheduleAdvance();
                            return;
                        }
                        if (!ok) {
                            Toast.makeText(MainActivity.this, "Odtwarzam z cache (brak połączenia z gateway).",
                                    Toast.LENGTH_SHORT).show();
                        }
                        if (advanceAfterRefresh && current.equals(before)) {
                            showNextAvailablePhoto();
                        } else {
                            showCurrent();
                        }
                    }
                });
            }
        });
    }

    private void showNextAvailablePhoto() {
        // The remainder of this pass and one complete new pass cover every photo.
        int limit = 2 * slideQueue.size();
        for (int attempt = 0; attempt < limit; attempt++) {
            String id = slideQueue.next();
            if (id != null && !unavailablePhotos.contains(id)) {
                showCurrent();
                return;
            }
        }
        photoStatus.setText("Brak dostępnych zdjęć.");
        photoStatus.setVisibility(View.VISIBLE);
        if (remoteMode) {
            scheduleAdvance();
        }
    }

    private void showCurrent() {
        if (!showingPhotos || slideQueue == null) {
            return;
        }
        if (slideQueue.isEmpty()) {
            releasePhoto();
            photoStatus.setText(remoteMode ? "Brak zdjęć lub połączenia z gateway." : "Brak zdjęć.");
            photoStatus.setVisibility(View.VISIBLE);
            scheduleAdvance();
            return;
        }
        String id = slideQueue.currentId();
        if (id == null) {
            releasePhoto();
            photoStatus.setVisibility(View.VISIBLE);
            scheduleAdvance();
            return;
        }
        if (remoteMode) {
            showRemotePhotoById(id);
        } else {
            showLocalPhotoById(id);
        }
    }

    private void showLocalPhotoById(final String path) {
        handler.removeCallbacks(advance);
        final File f = new File(path);
        final int token = ++generation;
        loading = true;
        worker.execute(new Runnable() {
            public void run() {
                final Bitmap b = decode(f);
                handler.post(new Runnable() {
                    public void run() {
                        if (token != generation || !showingPhotos) {
                            if (b != null) {
                                b.recycle();
                            }
                            return;
                        }
                        loading = false;
                        if (b != null) {
                            unavailablePhotos.remove(path);
                            releasePhoto();
                            displayed = b;
                            image.setImageBitmap(b);
                            photoStatus.setVisibility(View.GONE);
                        } else {
                            unavailablePhotos.add(path);
                            photoStatus.setText("Nie udało się odczytać zdjęcia");
                            photoStatus.setVisibility(View.VISIBLE);
                        }
                        scheduleAdvance();
                    }
                });
            }
        });
    }

    private void showRemotePhotoById(final String id) {
        handler.removeCallbacks(advance);
        final int token = ++generation;
        final GatewayClient client = gateway;
        loading = true;
        worker.execute(new Runnable() {
            public void run() {
                Bitmap bmp = null;
                try {
                    bmp = decode(client.photo(id));
                } catch (Exception ignored) {
                }
                final Bitmap result = bmp;
                handler.post(new Runnable() {
                    public void run() {
                        if (token != generation || !showingPhotos || !remoteMode) {
                            if (result != null) {
                                result.recycle();
                            }
                            return;
                        }
                        loading = false;
                        if (result != null) {
                            unavailablePhotos.remove(id);
                            releasePhoto();
                            displayed = result;
                            image.setImageBitmap(result);
                            updatePhotoBackdrop();
                            photoStatus.setVisibility(View.GONE);
                        } else {
                            unavailablePhotos.add(id);
                            photoStatus.setText("Nie udało się odczytać zdjęcia");
                            photoStatus.setVisibility(View.VISIBLE);
                        }
                        scheduleAdvance();
                    }
                });
            }
        });
    }

    private void loadOrder() {
        slideQueue.setMode(prefs().getString(PREF_ORDER, ORDER_SEQUENTIAL));
    }

    private void showSlideshowOptions() {
        final String[] items = {"Sekwencyjnie", "Losowy"};
        String currentOrder = ORDER_SEQUENTIAL;
        if (slideQueue != null) {
            currentOrder = slideQueue.mode();
        } else {
            currentOrder = prefs().getString(PREF_ORDER, ORDER_SEQUENTIAL);
        }
        final int current = currentOrder.equals(ORDER_SHUFFLE) ? 1 : 0;
        new AlertDialog.Builder(this).setTitle("Opcje pokazu")
            .setSingleChoiceItems(items, current, new DialogInterface.OnClickListener() {
                public void onClick(DialogInterface dialog, int which) {
                    dialog.dismiss();
                    String order = (which == 1) ? ORDER_SHUFFLE : ORDER_SEQUENTIAL;
                    prefs().edit().putString(PREF_ORDER, order).apply();
                    if (slideQueue != null) {
                        slideQueue.setMode(order);
                    }
                }
            }).show();
    }

    private TextView control(String label, final Runnable task) {
        TextView t = text(label, 19, TEXT, true);
        t.setGravity(Gravity.CENTER);
        t.setBackgroundDrawable(shape(PANEL, EDGE, 8));
        t.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                task.run();
            }
        });
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, -1, 1);
        lp.leftMargin = dp(4);
        lp.rightMargin = dp(4);
        photoControls.addView(t, lp);
        return t;
    }

    private void collect(File dir, ArrayList<File> list) {
        File[] files = dir.listFiles();
        if (files == null) {
            return;
        }
        for (File f : files) {
            String n = f.getName().toLowerCase(Locale.US);
            if (f.isFile() && (n.endsWith(".jpg") || n.endsWith(".jpeg") || n.endsWith(".png") || n.endsWith(".webp"))) {
                list.add(f);
            }
        }
    }

    private Bitmap decode(File file) {
        try {
            BitmapFactory.Options o = new BitmapFactory.Options();
            o.inJustDecodeBounds = true;
            BitmapFactory.decodeFile(file.getAbsolutePath(), o);
            int s = 1;
            while (o.outWidth / s > 1600 || o.outHeight / s > 1200) {
                s *= 2;
            }
            o.inJustDecodeBounds = false;
            o.inSampleSize = s;
            o.inPreferredConfig = Bitmap.Config.RGB_565;
            Bitmap b = BitmapFactory.decodeFile(file.getAbsolutePath(), o);
            if (b == null) {
                return null;
            }
            int rotation = 0;
            try {
                ExifInterface ex = new ExifInterface(file.getAbsolutePath());
                int r = ex.getAttributeInt(ExifInterface.TAG_ORIENTATION, 1);
                if (r == 6) {
                    rotation = 90;
                } else if (r == 3) {
                    rotation = 180;
                } else if (r == 8) {
                    rotation = 270;
                }
            } catch (Exception ignored) {
            }
            if (rotation != 0) {
                Matrix m = new Matrix();
                m.postRotate(rotation);
                Bitmap rotated = Bitmap.createBitmap(b, 0, 0, b.getWidth(), b.getHeight(), m, true);
                if (rotated != b) {
                    b.recycle();
                }
                b = rotated;
            }
            return b;
        } catch (Exception e) {
            return null;
        } catch (OutOfMemoryError e) {
            return null;
        }
    }

    private void scheduleAdvance() {
        handler.removeCallbacks(advance);
        if (active && !nightMode && showingPhotos && homePanel == null
                && ((slideQueue != null && slideQueue.size() > 0) || remoteMode)) {
            handler.postDelayed(advance, remoteMode ? 1000L * prefs().getInt("slide_seconds", 20) : 20000);
        }
    }

    private void releasePhoto() {
        clearPhotoBackdrop();
        if (image != null) {
            image.setImageDrawable(null);
        }
        if (displayed != null) {
            displayed.recycle();
            displayed = null;
        }
    }
}
