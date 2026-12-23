package rdbot.phone;

import android.content.Context;
import android.content.res.ColorStateList;
import android.graphics.Bitmap;
import android.graphics.BitmapShader;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Shader;
import android.graphics.Typeface;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.view.View;
import android.widget.TextView;

import java.io.DataInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.util.HashMap;
import java.util.Map;

/** 畫面用的顏色和小工具。顏色跟電腦版啟動器同一套。 */
final class Ui {
    static final int BG = 0xFF12141A;
    static final int CARD = 0xFF1B1E27;
    static final int CARD2 = 0xFF232733;
    static final int LINE = 0xFF2D3240;
    static final int TEXT = 0xFFE6E8EE;
    static final int DIM = 0xFF8A90A0;
    static final int ACCENT = 0xFF7AA2FF;
    static final int OK = 0xFF3CCF8E;
    static final int BAD = 0xFFF0566A;
    static final int WARN = 0xFFF2B84B;
    static final int INK = 0xFF0E1016;          // 亮色按鈕上的字

    /** 骰子名 → {中文, 範本檔}。 */
    private static final Map<String, String[]> DICE = new HashMap<>();

    static {
        die("assassin", "暗殺", "assassin_1_2_v0.npy");
        die("echo", "回音", "echo_1_u6.npy");
        die("joker", "小丑", "joker_1_10_v1.npy");
        die("timewinder", "時光", "timewinder_1_3_w0.npy");
        die("metastasis", "轉移", "metastasis_1_1_v0.npy");
        die("boulder", "巨石", "boulder_1_7_c4.npy");
        die("warp", "扭曲", "warp_1_4_0.npy");
        die("transfer", "轉換", "transfer_1_6_1.npy");
        die("sword", "魔劍", "sword_1_14_0.npy");
        die("melody", "旋律", "melody_1_6_0.npy");
        die("holysword", "聖劍", "holysword_1_0_0.npy");
        die("moon", "月", "moon_1_4_2.npy");
        die("soul", "搜魂", "soul_1_6_0.npy");
        die("snowball", "雪球", "snowball_1_10_0.npy");
        die("scope", "狙擊", "scope_1_14_0.npy");
    }

    private Ui() {
    }

    private static void die(String name, String zh, String file) {
        DICE.put(name, new String[] {zh, file});
    }

    static int dp(Context c, float v) {
        return Math.round(v * c.getResources().getDisplayMetrics().density);
    }

    static int alpha(int color, float a) {
        return (color & 0xFFFFFF) | (Math.round(a * 255) << 24);
    }

    /** top 以 a 的濃度疊在 base 上。 */
    static int mix(int top, int base, float a) {
        return Color.rgb(
                Math.round(Color.red(top) * a + Color.red(base) * (1 - a)),
                Math.round(Color.green(top) * a + Color.green(base) * (1 - a)),
                Math.round(Color.blue(top) * a + Color.blue(base) * (1 - a)));
    }

    /** 圓角底。radius 用 dp。 */
    static GradientDrawable round(Context c, int color, float radius) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(color);
        d.setCornerRadius(dp(c, radius));
        return d;
    }

    /** 按下有漣漪的底，漣漪跟著底的形狀。 */
    static RippleDrawable ripple(GradientDrawable content) {
        return new RippleDrawable(ColorStateList.valueOf(0x33FFFFFF), content, null);
    }

    /** 沒有底色、只有漣漪。 */
    static RippleDrawable ripple() {
        return new RippleDrawable(ColorStateList.valueOf(0x33FFFFFF), null, new ColorDrawable(Color.WHITE));
    }

    static TextView label(Context c, CharSequence s, float sp, int color) {
        TextView t = new TextView(c);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(color);
        return t;
    }

    static TextView bold(TextView t) {
        t.setTypeface(Typeface.DEFAULT_BOLD);
        return t;
    }

    /** 一顆骰子：有範本就畫圖，沒有就畫方塊加中文第一個字。 */
    static View dieView(Context c, File templates, String name) {
        String[] info = DICE.get(name);
        Bitmap b = info == null ? null : load(new File(templates, info[1]));
        String zh = info == null ? name : info[0];
        return new DieView(c, b, zh.isEmpty() ? "" : zh.substring(0, 1));
    }

    /** 讀 52x52x3 的 npy（v1 格式），讀不到回 null。 */
    private static Bitmap load(File f) {
        byte[] b = new byte[(int) f.length()];
        try (DataInputStream in = new DataInputStream(new FileInputStream(f))) {
            in.readFully(b);
        } catch (IOException e) {
            return null;
        }
        if (b.length < 10) {
            return null;
        }
        int at = 10 + ((b[8] & 255) | (b[9] & 255) << 8);
        if (b.length != at + 52 * 52 * 3) {
            return null;
        }
        int[] px = new int[52 * 52];
        for (int i = 0; i < px.length; i++, at += 3) {
            px[i] = Color.rgb(b[at] & 255, b[at + 1] & 255, b[at + 2] & 255);
        }
        return Bitmap.createBitmap(px, 52, 52, Bitmap.Config.ARGB_8888);
    }

    /** 正方形、圓角 6dp。 */
    private static final class DieView extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
        private final Matrix matrix = new Matrix();
        private final BitmapShader shader;
        private final String letter;

        DieView(Context c, Bitmap bitmap, String letter) {
            super(c);
            shader = bitmap == null ? null
                    : new BitmapShader(bitmap, Shader.TileMode.CLAMP, Shader.TileMode.CLAMP);
            this.letter = letter;
            paint.setTextAlign(Paint.Align.CENTER);
        }

        @Override
        protected void onMeasure(int w, int h) {
            int size = MeasureSpec.getSize(w);
            setMeasuredDimension(size, size);
        }

        @Override
        protected void onDraw(Canvas canvas) {
            float s = getWidth();
            float r = dp(getContext(), 6);
            if (shader != null) {
                matrix.setScale(s / 52, s / 52);
                shader.setLocalMatrix(matrix);
                paint.setShader(shader);
                canvas.drawRoundRect(0, 0, s, s, r, r, paint);
                return;
            }
            paint.setColor(CARD2);
            canvas.drawRoundRect(0, 0, s, s, r, r, paint);
            paint.setColor(TEXT);
            paint.setTextSize(s * 0.55f);
            canvas.drawText(letter, s / 2, s / 2 - (paint.ascent() + paint.descent()) / 2, paint);
        }
    }
}
