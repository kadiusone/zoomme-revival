package io.kadius.zoomme.launcher;

import android.app.Service;
import android.content.Intent;
import android.os.IBinder;
import android.os.PowerManager;

public final class NightWakeService extends Service {
    private PowerManager.WakeLock wakeLock;

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        releaseWakeLock();
        if (!ScreenSchedule.isNight(this)) {
            stopSelf(startId);
            return START_NOT_STICKY;
        }
        PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Zoom.me:NightSchedule");
        wakeLock.acquire(ScreenSchedule.millisUntilMorning(this) + 60000);
        return START_STICKY;
    }

    @Override public void onDestroy() {
        releaseWakeLock();
        super.onDestroy();
    }

    private void releaseWakeLock() {
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        wakeLock = null;
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
