package rdbot.phone;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.Process;
import android.os.SystemClock;
import android.util.DisplayMetrics;
import android.util.Log;
import android.view.Display;
import android.view.Surface;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;

/** 前景服務：錄螢幕，另開執行緒跑 Python。 */
public class RunService extends Service {
    static final String EXTRA_CODE = "resultCode";
    static final String EXTRA_DATA = "data";
    static final String EXTRA_DECK = "deck";
    static final String EXTRA_ARGS = "args";
    private static final String ACTION_STOP = "rdbot.phone.STOP";
    private static final String CHANNEL = "run";
    private static final int NOTE_ID = 1;

    static volatile boolean running;
    static volatile String status = "";
    static volatile long startedAt;          // elapsedRealtime，畫面算跑了多久
    private static volatile String why = "";
    private static volatile Bridge bridge;

    private final Handler main = new Handler(Looper.getMainLooper());
    private MediaProjection projection;
    private MediaProjection.Callback callback;
    private VirtualDisplay display;
    private PowerManager.WakeLock wakeLock;

    /** 停掉腳本。沒在跑就不做事。 */
    static void stop(String reason) {
        if (!running || !why.isEmpty()) {
            return;
        }
        why = reason;
        RunLog.addTimed("停止：" + reason);
        Bridge b = bridge;
        if (b != null) {
            b.wake();
        }
    }

    static String stopReason() {
        return why;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stop("按了通知的停止");
        } else if (intent != null && !running) {
            start(intent);
        }
        if (!running) {
            stopSelf();
        }
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        stop("服務被系統關掉了");
        release();
        super.onDestroy();
    }

    private void start(Intent intent) {
        why = "";
        startedAt = SystemClock.elapsedRealtime();
        running = true;
        String deck = intent.getStringExtra(EXTRA_DECK);
        String args = intent.getStringExtra(EXTRA_ARGS);
        status = "執行中：" + deck;
        try {
            Notification note = notification(deck);
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTE_ID, note, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION);
            } else {
                startForeground(NOTE_ID, note);
            }
            capture(intent);
            wake();
            TouchService touch = TouchService.self;
            if (touch != null) {
                touch.kick();
            }
            Thread t = new Thread(null, () -> runPython(deck, args), "rdbot-python", 16L << 20);
            t.start();
        } catch (Throwable e) {
            RunLog.add(Log.getStackTraceString(e));
            status = "開始失敗：" + e;
            finish();
        }
    }

    @SuppressWarnings("deprecation")
    private void capture(Intent intent) {
        int code = intent.getIntExtra(EXTRA_CODE, 0);
        Intent data = Build.VERSION.SDK_INT >= 34        // 13 的新版寫法有錯，會閃退
                ? intent.getParcelableExtra(EXTRA_DATA, Intent.class)
                : intent.getParcelableExtra(EXTRA_DATA);
        MediaProjectionManager manager = getSystemService(MediaProjectionManager.class);
        projection = manager.getMediaProjection(code, data);
        if (projection == null) {
            throw new IllegalStateException("拿不到錄螢幕授權");
        }
        callback = new MediaProjection.Callback() {
            @Override
            public void onStop() {
                RunService.stop("錄螢幕被系統停掉了（鎖定螢幕、或按了系統的停止）");
            }
        };
        projection.registerCallback(callback, main);

        DisplayMetrics m = new DisplayMetrics();
        getSystemService(DisplayManager.class).getDisplay(Display.DEFAULT_DISPLAY).getRealMetrics(m);
        int sw = Math.min(m.widthPixels, m.heightPixels);
        int sh = Math.max(m.widthPixels, m.heightPixels);
        int scale = sw >= 1080 ? 2 : 1;
        Bridge b = new Bridge(sw, sh, sw / scale, sh / scale);
        bridge = b;
        Surface surface = b.open();
        display = projection.createVirtualDisplay("rdbot", sw / scale, sh / scale, m.densityDpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, surface, null, null);
        RunLog.add("螢幕 " + sw + "x" + sh + "，影像 " + sw / scale + "x" + sh / scale);
    }

    /** 螢幕一鎖，錄影就被系統停掉，所以跑的時候讓螢幕亮著。 */
    @SuppressWarnings("deprecation")
    private void wake() {
        wakeLock = getSystemService(PowerManager.class)
                .newWakeLock(PowerManager.SCREEN_BRIGHT_WAKE_LOCK, "rdbot:run");
        wakeLock.acquire();
    }

    private void runPython(String deck, String args) {
        String result = "出錯了，看紀錄";
        try {
            Process.setThreadPriority(Process.THREAD_PRIORITY_DISPLAY);
            if (!Python.isStarted()) {
                Python.start(new AndroidPlatform(this));
            }
            File dir = new File(getFilesDir(), "data");
            result = Python.getInstance().getModule("phone")
                    .callAttr("run", bridge, dir.getAbsolutePath(), deck, args).toString();
        } catch (Throwable e) {
            RunLog.add(Log.getStackTraceString(e));
            result = "出錯：" + e;
        } finally {
            RunLog.addTimed(result);
            status = result;
            main.post(this::finish);
        }
    }

    /** 主執行緒叫：腳本結束後收尾。 */
    private void finish() {
        release();
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
        running = false;
    }

    /** 放掉錄影和喚醒鎖，叫幾次都只做一次。一個壞掉不能害後面沒放。 */
    private void release() {
        if (display != null) {
            quietly(display::release);
            display = null;
        }
        if (projection != null) {
            MediaProjection p = projection;
            projection = null;
            quietly(() -> p.unregisterCallback(callback));
            quietly(p::stop);
        }
        Bridge b = bridge;
        if (b != null) {
            quietly(b::close);      // ImageReader
        }
        if (wakeLock != null) {
            PowerManager.WakeLock w = wakeLock;
            wakeLock = null;
            quietly(w::release);
        }
    }

    private static void quietly(Runnable r) {
        try {
            r.run();
        } catch (RuntimeException e) {
            RunLog.add("收尾出錯：" + e);
        }
    }

    private Notification notification(String deck) {
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CHANNEL, "執行中", NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(this, 0,
                new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        PendingIntent stop = PendingIntent.getService(this, 1,
                new Intent(this, RunService.class).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.notify)
                .setContentTitle("RD 腳本執行中")
                .setContentText(deck)
                .setContentIntent(open)
                .setOngoing(true)
                .addAction(new Notification.Action.Builder(null, "停止", stop).build())
                .build();
    }
}
