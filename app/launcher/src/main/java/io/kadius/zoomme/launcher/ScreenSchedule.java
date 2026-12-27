package io.kadius.zoomme.launcher;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;
import android.os.PowerManager;

import java.util.Calendar;

public final class ScreenSchedule extends BroadcastReceiver {
    static final String APPLY = "io.kadius.zoomme.launcher.APPLY_SCREEN_SCHEDULE";
    private static final String ALARM = "io.kadius.zoomme.launcher.SCREEN_ALARM";

    static SharedPreferences settings(Context context) {
        return context.getSharedPreferences("screen_schedule", Context.MODE_PRIVATE);
    }

    static int start(SharedPreferences settings) { return settings.getInt("start", 23 * 60); }
    static int end(SharedPreferences settings) { return settings.getInt("end", 7 * 60); }

    static boolean isNight(Context context) {
        SharedPreferences settings = settings(context);
        if (!settings.getBoolean("enabled", false)) return false;
        Calendar now = Calendar.getInstance();
        int minute = now.get(Calendar.HOUR_OF_DAY) * 60 + now.get(Calendar.MINUTE);
        int start = start(settings);
        int end = end(settings);
        if (start == end) return false;
        return start < end ? minute >= start && minute < end : minute >= start || minute < end;
    }

    private static long nextBoundary(Calendar now, int minute) {
        Calendar boundary = (Calendar) now.clone();
        boundary.set(Calendar.HOUR_OF_DAY, minute / 60);
        boundary.set(Calendar.MINUTE, minute % 60);
        boundary.set(Calendar.SECOND, 0);
        boundary.set(Calendar.MILLISECOND, 0);
        if (!boundary.after(now)) boundary.add(Calendar.DAY_OF_YEAR, 1);
        return boundary.getTimeInMillis();
    }

    static long millisUntilMorning(Context context) {
        Calendar now = Calendar.getInstance();
        return nextBoundary(now, end(settings(context))) - now.getTimeInMillis();
    }

    static void arm(Context context) {
        SharedPreferences settings = settings(context);
        // The ZM7WIFI firmware downgrades wakeup alarms to ordinary RTC alarms.
        if ("ZM7WIFI".equals(Build.MODEL)) {
            Intent guard = new Intent(context, NightWakeService.class);
            if (isNight(context)) context.startService(guard);
            else context.stopService(guard);
        }
        AlarmManager alarms = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        Intent event = new Intent(context, ScreenSchedule.class).setAction(ALARM);
        PendingIntent pending = PendingIntent.getBroadcast(context, 0, event, PendingIntent.FLAG_IMMUTABLE);
        if (!settings.getBoolean("enabled", false) || start(settings) == end(settings)) {
            alarms.cancel(pending);
            return;
        }
        Calendar now = Calendar.getInstance();
        long next = Math.min(nextBoundary(now, start(settings)), nextBoundary(now, end(settings)));
        alarms.set(AlarmManager.RTC_WAKEUP, next, pending);
    }

    @Override public void onReceive(Context context, Intent intent) {
        arm(context);
        if (!settings(context).getBoolean("enabled", false)) return;
        Intent apply = new Intent(context, MainActivity.class).setAction(APPLY);
        apply.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        if (ALARM.equals(intent.getAction()) && !isNight(context)) {
            PowerManager power = (PowerManager) context.getSystemService(Context.POWER_SERVICE);
            PowerManager.WakeLock wake = power.newWakeLock(
                PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ACQUIRE_CAUSES_WAKEUP,
                "Zoom.me:Schedule");
            wake.acquire(5000);
        }
        if (!Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) context.startActivity(apply);
    }
}
