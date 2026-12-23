package rdbot.phone;

import android.graphics.PixelFormat;
import android.media.Image;
import android.media.ImageReader;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import android.view.Surface;

import java.nio.ByteBuffer;

/** phone.py 的 j。public 的方法是給 Python 叫的。 */
public final class Bridge {
    private static final String GAME = "com.percent.royaldice";

    private final int screenW;
    private final int screenH;
    private final int frameW;
    private final int frameH;
    private final Object lock = new Object();
    private final byte[] buf;           // 每次都用同一塊
    private HandlerThread thread;
    private ImageReader reader;
    private Image latest;               // 最新一張，先不複製
    private boolean fresh;
    private boolean closed;
    private String loggedBounds = "";

    Bridge(int screenW, int screenH, int frameW, int frameH) {
        this.screenW = screenW;
        this.screenH = screenH;
        this.frameW = frameW;
        this.frameH = frameH;
        buf = new byte[frameW * frameH * 4];
    }

    /** 開始收畫面，回傳給 VirtualDisplay 畫的 Surface。 */
    Surface open() {
        thread = new HandlerThread("rdbot-frame");
        thread.start();
        reader = ImageReader.newInstance(frameW, frameH, PixelFormat.RGBA_8888, 3);
        reader.setOnImageAvailableListener(this::onImage, new Handler(thread.getLooper()));
        return reader.getSurface();
    }

    private void onImage(ImageReader r) {
        synchronized (lock) {
            if (closed) {
                return;
            }
            Image image = r.acquireLatestImage();
            if (image == null) {
                return;
            }
            if (latest != null) {
                latest.close();
            }
            latest = image;
            fresh = true;
            lock.notifyAll();
        }
    }

    /** 按停止時叫醒在等畫面的人。 */
    void wake() {
        synchronized (lock) {
            lock.notifyAll();
        }
    }

    void close() {
        synchronized (lock) {
            if (closed) {
                return;
            }
            closed = true;
            if (latest != null) {
                latest.close();
                latest = null;
            }
            if (reader != null) {
                reader.close();
                thread.quitSafely();
            }
            lock.notifyAll();
        }
    }

    /** 有新畫面就回傳 RGBA（沒有列補位）；等到時間到還沒有就回 null。 */
    public byte[] frame(int timeoutMs) {
        synchronized (lock) {
            long end = SystemClock.uptimeMillis() + timeoutMs;
            while (!fresh && !closed && RunService.stopReason().isEmpty()) {
                long left = end - SystemClock.uptimeMillis();
                if (left <= 0) {
                    break;
                }
                try {
                    lock.wait(left);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return null;
                }
            }
            if (!fresh || closed) {
                return null;
            }
            Image.Plane plane = latest.getPlanes()[0];
            ByteBuffer b = plane.getBuffer();
            int stride = plane.getRowStride();
            int row = frameW * 4;
            if (stride == row) {
                b.position(0);
                b.get(buf, 0, row * frameH);
            } else {
                for (int y = 0; y < frameH; y++) {
                    b.position(y * stride);
                    b.get(buf, y * row, row);
                }
            }
            fresh = false;
            return buf;
        }
    }

    public boolean tap(double x, double y) {
        TouchService s = TouchService.self;
        return s != null && s.tap(x, y);
    }

    public boolean swipe(double x1, double y1, double x2, double y2, int ms) {
        TouchService s = TouchService.self;
        return s != null && s.swipe(x1, y1, x2, y2, ms);
    }

    public String stopped() {
        return RunService.stopReason();
    }

    public String foreground() {
        TouchService s = TouchService.self;
        if (s == null) {
            return "";
        }
        String pkg = s.front();
        if (GAME.equals(pkg) && !s.bounds().equals(loggedBounds)) {
            loggedBounds = s.bounds();
            RunLog.add("遊戲視窗範圍：" + loggedBounds);
        }
        return pkg;
    }

    public void log(String text) {
        RunLog.add(text);
    }

    public int[] size() {
        return new int[] {screenW, screenH, frameW, frameH};
    }
}
