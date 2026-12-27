package io.kadius.zoomme.launcher;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.TimePickerDialog;
import android.content.DialogInterface;
import android.content.SharedPreferences;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.LinearLayout;
import android.widget.TimePicker;
import android.widget.Toast;

import java.util.Locale;

final class ScreenScheduleDialog {
    private final Activity activity;
    private int start;
    private int end;

    ScreenScheduleDialog(Activity activity) { this.activity = activity; }

    void show(final Runnable saved, final Runnable dismissed) {
        final SharedPreferences settings = ScreenSchedule.settings(activity);
        start = ScreenSchedule.start(settings);
        end = ScreenSchedule.end(settings);

        LinearLayout fields = new LinearLayout(activity);
        fields.setOrientation(LinearLayout.VERTICAL);
        int padding = Math.round(20 * activity.getResources().getDisplayMetrics().density);
        fields.setPadding(padding, 0, padding, 0);
        final CheckBox enabled = new CheckBox(activity);
        enabled.setText("Włącz harmonogram");
        enabled.setChecked(settings.getBoolean("enabled", false));
        fields.addView(enabled);
        fields.addView(timeButton(true));
        fields.addView(timeButton(false));

        final AlertDialog dialog = new AlertDialog.Builder(activity)
            .setTitle("Harmonogram ekranu")
            .setView(fields)
            .setPositiveButton("Zapisz", null)
            .setNegativeButton("Anuluj", null)
            .create();
        dialog.setOnDismissListener(new DialogInterface.OnDismissListener() {
            public void onDismiss(DialogInterface ignored) { dismissed.run(); }
        });
        dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        dialog.show();
        dialog.getButton(DialogInterface.BUTTON_POSITIVE).setOnClickListener(new View.OnClickListener() {
            public void onClick(View view) {
                if (enabled.isChecked() && start == end) {
                    Toast.makeText(activity, "Ustaw różne godziny wygaszenia i pobudki", Toast.LENGTH_SHORT).show();
                    return;
                }
                settings.edit().putBoolean("enabled", enabled.isChecked())
                    .putInt("start", start).putInt("end", end).apply();
                dialog.dismiss();
                saved.run();
            }
        });
    }

    private Button timeButton(final boolean forStart) {
        final Button button = new Button(activity);
        button.setText(label(forStart));
        button.setOnClickListener(new View.OnClickListener() {
            public void onClick(View view) {
                int minute = forStart ? start : end;
                TimePickerDialog picker = new TimePickerDialog(activity, new TimePickerDialog.OnTimeSetListener() {
                    public void onTimeSet(TimePicker widget, int hour, int minute) {
                        if (forStart) start = hour * 60 + minute;
                        else end = hour * 60 + minute;
                        button.setText(label(forStart));
                    }
                }, minute / 60, minute % 60, true);
                picker.setTitle(forStart ? "Godzina wygaszenia" : "Godzina pobudki");
                picker.getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                picker.show();
            }
        });
        return button;
    }

    private String label(boolean forStart) {
        int minute = forStart ? start : end;
        return String.format(Locale.US, "%s  %02d:%02d",
            forStart ? "Wygaszenie" : "Pobudka", minute / 60, minute % 60);
    }
}
