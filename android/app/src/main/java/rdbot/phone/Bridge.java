package rdbot.phone;

import android.graphics.PixelFormat;
import android.media.Image;
import android.media.ImageReader;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import android.view.Surface;

import java.nio.ByteBuffer;
import java.util.function.Consumer;

/** phone.py 的 j。public 的方法是給 Python 叫的。 */
public final class Bridge {
    static final String GAME = "com.percent.royaldice";

    /** 一種大小配一個 reader 和一塊暫存；旋轉、摺疊就整組換掉。 */
    private static final class Shape {
        final int screenW;
        final int screenH;
        final int frameW;
        final int frameH;
        final ImageReader reader;
        final byte[] buf;           // 每次都用同一塊

        Shape(int screenW, int screenH, int frameW, int frameH) {
            this.screenW = screenW;
            this.screenH = screenH;
            this.frameW = frameW;
            this.frameH = frameH;
            reader = ImageReader.newInstance(frameW, frameH, PixelFormat.RGBA_8888, 3);
            buf = new byte[frameW * frameH * 4];
        }
    }

    private final Object lock = new Object();
    private final HandlerThread thread = new HandlerThread("rdbot-frame");
    private Handler frames;
    private Shape cur;
    private Shape shown;                // frame() 最近回傳的那張屬於哪一組
    private Image latest;               // 最新一張，先不複製
    private boolean fresh;
    private boolean closed;
    private boolean loggedShort;
    private String loggedBounds = "";

    /** 開始收畫面，回傳給 VirtualDisplay 畫的 Surface。 */
    Surface open(int screenW, int screenH, int frameW, int frameH) {
        thread.start();
        frames = new Handler(thread.getLooper());
        synchronized (lock) {
            cur = shape(screenW, screenH, frameW, frameH);
            return cur.reader.getSurface();
        }
    }

    private Shape shape(int screenW, int screenH, int frameW, int frameH) {
        Shape s = new Shape(screenW, screenH, frameW, frameH);
        s.reader.setOnImageAvailableListener(this::onImage, frames);
        return s;
    }

    /** 螢幕大小變了。attach 把 VirtualDisplay 接到新的 Surface，接好（或失敗）才關舊的 reader。 */
    void resize(int screenW, int screenH, int frameW, int frameH, Consumer<Surface> attach) {
        Shape old;
        Shape next;
        synchronized (lock) {
            if (closed) {
                return;
            }
            old = cur;
            next = shape(screenW, screenH, frameW, frameH);
            cur = next;                 // 先換，新 reader 的第一張才不會被丟掉
            dropLatest();
        }
        try {
            attach.accept(next.reader.getSurface());
        } finally {
            synchronized (lock) {
                old.reader.close();
            }
        }
    }

    private void dropLatest() {
        if (latest != null) {
            latest.close();
            latest = null;
        }
        fresh = false;
    }

    private void onImage(ImageReader r) {
        synchronized (lock) {
            if (closed) {
                return;
            }
            if (r != cur.reader) {      // 舊 reader 晚到的回呼
                try {
                    Image stale = r.acquireLatestImage();
                    if (stale != null) {
                        stale.close();
                    }
                } catch (IllegalStateException e) {
                    // 已經關掉了
                }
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
            dropLatest();
            if (cur != null) {
                cur.reader.close();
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
            Shape s = cur;
            Image.Plane plane = latest.getPlanes()[0];
            ByteBuffer b = plane.getBuffer();
            int stride = plane.getRowStride();
            int row = s.frameW * 4;
            fresh = false;
            if ((long) (s.frameH - 1) * stride + row > b.limit()) {
                if (!loggedShort) {
                    loggedShort = true;
                    RunLog.add("畫面資料比預期短：" + b.limit() + " bytes，列距 " + stride
                            + "，影像 " + s.frameW + "x" + s.frameH);
                }
                return null;
            }
            if (stride == row) {
                b.position(0);
                b.get(s.buf, 0, row * s.frameH);
            } else {
                for (int y = 0; y < s.frameH; y++) {
                    b.position(y * stride);
                    b.get(s.buf, y * row, row);
                }
            }
            shown = s;
            return s.buf;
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
        if (GAME.equals(pkg)) {
            int[] w = s.bounds();
            String text = "[" + w[0] + "," + w[1] + "][" + w[2] + "," + w[3] + "]";
            if (!text.equals(loggedBounds)) {
                loggedBounds = text;
                RunLog.add("遊戲視窗範圍：" + text);
            }
        }
        return pkg;
    }

    public void log(String text) {
        RunLog.add(text);
    }

    /** screenW, screenH, frameW, frameH：最近一次 frame() 回傳的那張的。 */
    public int[] size() {
        synchronized (lock) {
            Shape s = shown != null ? shown : cur;
            return new int[] {s.screenW, s.screenH, s.frameW, s.frameH};
        }
    }

    /** 遊戲視窗在螢幕上的左、上、右、下；不知道就四個 0。 */
    public int[] window() {
        TouchService s = TouchService.self;
        return s == null ? new int[4] : s.bounds().clone();
    }
}
