package rdbot.phone;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.graphics.Path;
import android.graphics.Rect;
import android.os.Handler;
import android.os.HandlerThread;
import android.view.KeyEvent;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/** 無障礙服務：替腳本點畫面、看最前面是哪個 App、音量下鍵停止。 */
public class TouchService extends AccessibilityService {
    static volatile TouchService self;

    private static final int TAP_MS = 30;
    private static final int STEP_MS = 16;

    private HandlerThread workThread;       // 算最前面的 App
    private HandlerThread gestureThread;    // 收手勢的回呼
    private Handler work;
    private Handler gestures;
    private volatile String front = "";
    private volatile int[] bounds = new int[4];    // 最近一次遊戲的視窗；陣列換新的，不改內容
    private volatile String eventPkg = "";          // 最近一次換畫面的 App，抓不到視窗時才用
    private volatile int eventWindow = -1;
    private int lastId = -1;
    private String lastPkg = "";
    private boolean eating;                 // 吃掉了按下，放開也要吃掉

    private final Runnable refresh = new Runnable() {
        @Override
        public void run() {
            update();
            Handler h = work;               // 斷線時會變成 null
            if (h != null) {
                h.removeCallbacks(this);
                if (RunService.running) {
                    h.postDelayed(this, 1000);
                }
            }
        }
    };

    @Override
    protected void onServiceConnected() {
        quitThreads();
        workThread = new HandlerThread("rdbot-front");
        workThread.start();
        work = new Handler(workThread.getLooper());
        gestureThread = new HandlerThread("rdbot-gesture");
        gestureThread.start();
        gestures = new Handler(gestureThread.getLooper());
        self = this;
        kick();
    }

    /** 馬上重算一次最前面的 App（開始跑的時候也要叫，才會每秒重算）。 */
    void kick() {
        Handler h = work;
        if (h != null) {
            h.removeCallbacks(refresh);
            h.post(refresh);
        }
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event.getEventType() == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {
            CharSequence p = event.getPackageName();
            eventPkg = p == null ? "" : p.toString();
            eventWindow = event.getWindowId();
        }
        kick();
    }

    @Override
    public void onInterrupt() {
    }

    @Override
    public boolean onUnbind(android.content.Intent intent) {
        gone();
        return super.onUnbind(intent);
    }

    @Override
    public void onDestroy() {
        gone();
        super.onDestroy();
    }

    private void gone() {
        if (self != this) {
            return;
        }
        self = null;
        RunService.stop("點擊權限（無障礙）被關掉了");
        front = "";
        eventPkg = "";
        quitThreads();
    }

    private void quitThreads() {
        if (workThread != null) {
            workThread.quitSafely();
            gestureThread.quitSafely();
            workThread = null;
            work = null;
        }
    }

    /** 只在 work 執行緒跑。找不到（例如通知欄拉下來）就是空字串，腳本會暫停。 */
    private void update() {
        String pkg = "";
        Rect r = new Rect();
        try {
            List<AccessibilityWindowInfo> windows = getWindows();
            if (windows.isEmpty()) {            // 有些手機一個視窗都不給
                pkg = rootPackage();
                if (pkg.isEmpty()) {
                    pkg = eventPkg;
                }
            }
            for (AccessibilityWindowInfo w : windows) {
                if (!w.isActive()) {
                    continue;
                }
                if (w.getType() != AccessibilityWindowInfo.TYPE_APPLICATION) {
                    break;                      // 通知欄之類：就是空字串，不走後備
                }
                if (w.getId() != lastId || lastPkg.isEmpty()) {
                    AccessibilityNodeInfo root = w.getRoot();
                    CharSequence p = root == null ? null : root.getPackageName();
                    lastPkg = p == null ? "" : p.toString();
                    lastId = w.getId();
                }
                pkg = lastPkg;
                if (pkg.isEmpty()) {
                    pkg = rootPackage();
                }
                // 事件要是同一個視窗的才信，不然可能是上一個 App 留下的
                if (pkg.isEmpty() && w.getId() == eventWindow) {
                    pkg = eventPkg;
                }
                w.getBoundsInScreen(r);
                break;
            }
        } catch (RuntimeException e) {
            pkg = "";
            lastId = -1;
        }
        if (Bridge.GAME.equals(pkg) && !r.isEmpty()) {
            bounds = new int[] {r.left, r.top, r.right, r.bottom};
        }
        front = pkg;
    }

    private String rootPackage() {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        CharSequence p = root == null ? null : root.getPackageName();
        return p == null ? "" : p.toString();
    }

    String front() {
        return front;
    }

    int[] bounds() {
        return bounds;
    }

    void clearBounds() {
        bounds = new int[4];
    }

    @Override
    protected boolean onKeyEvent(KeyEvent e) {
        if (e.getKeyCode() != KeyEvent.KEYCODE_VOLUME_DOWN) {
            return false;
        }
        if (e.getAction() == KeyEvent.ACTION_DOWN) {
            if (RunService.running) {
                eating = true;
                RunService.stop("按了音量下鍵");
            } else if (e.getRepeatCount() == 0) {
                eating = false;
            }
            return eating;
        }
        boolean r = eating;
        eating = false;
        return r;
    }

    boolean tap(double x, double y) {
        Path p = new Path();
        p.moveTo(Math.round(x), Math.round(y));
        List<GestureDescription.StrokeDescription> list = new ArrayList<>();
        list.add(new GestureDescription.StrokeDescription(p, 0, TAP_MS));
        return send(list, TAP_MS);
    }

    /**
     * 系統對單一手勢每 100 毫秒才送一次位置，短拖曳遊戲認不出來。
     * 所以切成很多段接續的手勢，每段 16 毫秒，最後原地停一段才放開。
     */
    boolean swipe(double x1, double y1, double x2, double y2, int ms) {
        int n = Math.max(2, ms / STEP_MS);
        List<GestureDescription.StrokeDescription> list = new ArrayList<>(n + 1);
        int px = (int) Math.round(x1);
        int py = (int) Math.round(y1);
        GestureDescription.StrokeDescription stroke = null;
        for (int i = 1; i <= n + 1; i++) {
            int k = Math.min(i, n);
            int x = (int) Math.round(x1 + (x2 - x1) * k / n);
            int y = (int) Math.round(y1 + (y2 - y1) * k / n);
            Path p = new Path();
            p.moveTo(px, py);
            if (x != px || y != py) {
                p.lineTo(x, y);
            }
            boolean more = i <= n;
            stroke = stroke == null
                    ? new GestureDescription.StrokeDescription(p, 0, STEP_MS, more)
                    : stroke.continueStroke(p, 0, STEP_MS, more);
            list.add(stroke);
            px = x;
            py = y;
        }
        return send(list, (n + 1) * STEP_MS);
    }

    /** 一口氣全部送出（系統會排在前一段後面），等最後一段做完。不能在主執行緒叫。 */
    private synchronized boolean send(List<GestureDescription.StrokeDescription> list, int totalMs) {
        CountDownLatch done = new CountDownLatch(1);
        AtomicBoolean ok = new AtomicBoolean();
        for (int i = 0; i < list.size(); i++) {
            boolean last = i == list.size() - 1;
            GestureResultCallback callback = new GestureResultCallback() {
                @Override
                public void onCompleted(GestureDescription g) {
                    if (last) {
                        ok.set(true);
                        done.countDown();
                    }
                }

                @Override
                public void onCancelled(GestureDescription g) {
                    done.countDown();
                }
            };
            GestureDescription g = new GestureDescription.Builder().addStroke(list.get(i)).build();
            if (!dispatchGesture(g, callback, gestures)) {
                return false;
            }
        }
        try {
            return done.await(totalMs + 1000L, TimeUnit.MILLISECONDS) && ok.get();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return false;
        }
    }
}
