package rdbot.phone;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.content.res.Configuration;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.projection.MediaProjectionConfig;
import android.media.projection.MediaProjectionManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.Settings;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.TextUtils;
import android.text.style.ForegroundColorSpan;
import android.util.Log;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.regex.Pattern;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

public class MainActivity extends Activity {
    private static final String GAME = "com.percent.royaldice";
    private static final int ASK_NOTIFY = 1;
    private static final int ASK_CAPTURE = 2;

    private static volatile boolean ready;          // 資料檔解壓好了沒
    private static volatile boolean preparing;
    private static volatile String prepareError = "";

    private static final Pattern TIME = Pattern.compile("^\\d{2}:\\d{2}:\\d{2}");

    private final Handler ui = new Handler(Looper.getMainLooper());
    private final Maker maker = Maker.of(Build.MANUFACTURER, Build.BRAND);
    private SharedPreferences prefs;

    private View dot;
    private TextView pill;
    private TextView[] tabs;
    private View[] pages;
    private int tab;                                // 0 牌組、1 紀錄
    private View accessCard;
    private TextView accessTitle;
    private TextView accessText;
    private boolean accessOn;                       // 系統設定裡開了沒，回到畫面時查
    private long accessOffAt;                       // 設定開著但服務沒跑，從什麼時候開始算
    private TextView batteryNote;
    private LinearLayout grid;
    private final List<DeckCard> cards = new ArrayList<>();
    private boolean decksShown;
    private TextView fullStatus;
    private ScrollView logScroll;
    private TextView logText;
    private TextView logEmpty;
    private int shownVersion = -1;
    private boolean follow = true;                  // 紀錄跟著捲到最底；使用者往上看就不跟
    private TextView main;                          // 底下那顆大按鈕
    private Step shownStep;

    /** 大按鈕現在該做什麼。 */
    private enum Step {
        PREPARING("正在準備檔案…", Ui.CARD2, Ui.DIM, false),
        RETRY("準備檔案失敗，按這裡重試", Ui.CARD2, Ui.TEXT, true),
        ACCESS("開啟點擊權限", Ui.ACCENT, Ui.INK, true),
        PICK("先選一副牌組", Ui.CARD2, Ui.DIM, false),
        START("開始", Ui.ACCENT, Ui.INK, true),
        STOP("停止", Ui.BAD, 0xFFFFFFFF, true),
        STOPPING("停止中…", Ui.CARD2, Ui.DIM, false);

        final String text;
        final int back;
        final int front;
        final boolean enabled;

        Step(String text, int back, int front, boolean enabled) {
            this.text = text;
            this.back = back;
            this.front = front;
            this.enabled = enabled;
        }
    }

    private static final class DeckCard {
        String deck;
        View view;
        View check;
        GradientDrawable back;
    }

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            refresh();
            ui.postDelayed(this, 500);
        }
    };

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        prefs = getSharedPreferences("main", MODE_PRIVATE);
        build();
        showTab(saved != null ? saved.getInt("tab") : RunService.running ? 1 : 0);
        prepare(getApplicationContext());
        refresh();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putInt("tab", tab);
    }

    @Override
    protected void onStart() {
        super.onStart();
        ui.post(tick);
    }

    @Override
    protected void onResume() {
        super.onResume();
        batteryNote.setText(batteryFree() ? "已開啟" : "沒開的話，跑到一半可能被手機關掉");
        accessOn = accessEnabled();
        accessOffAt = 0;
    }

    @Override
    protected void onStop() {
        ui.removeCallbacks(tick);
        super.onStop();
    }

    private int dp(float v) {
        return Ui.dp(this, v);
    }

    private LinearLayout column() {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        return l;
    }

    private static LinearLayout.LayoutParams params(int w, int h) {
        return new LinearLayout.LayoutParams(w, h);
    }

    private LinearLayout.LayoutParams below(int top) {
        LinearLayout.LayoutParams p = params(-1, -2);
        p.topMargin = dp(top);
        return p;
    }

    private View line() {
        View v = new View(this);
        v.setBackgroundColor(Ui.LINE);
        v.setLayoutParams(params(-1, dp(1)));
        return v;
    }

    private LinearLayout card() {
        LinearLayout c = column();
        c.setBackground(Ui.round(this, Ui.CARD, 14));
        c.setClipToOutline(true);
        return c;
    }

    /** 平板、摺疊機打開時不要拉得太寬。 */
    private LinearLayout narrow() {
        LinearLayout l = new LinearLayout(this) {
            @Override
            protected void onMeasure(int w, int h) {
                int max = dp(600);
                if (MeasureSpec.getSize(w) > max) {
                    w = MeasureSpec.makeMeasureSpec(max, MeasureSpec.EXACTLY);
                }
                super.onMeasure(w, h);
            }
        };
        l.setOrientation(LinearLayout.VERTICAL);
        return l;
    }

    private void build() {
        LinearLayout root = column();
        LinearLayout upper = narrow();
        upper.addView(header(), params(-1, -2));

        LinearLayout bar = new LinearLayout(this);
        bar.setBackground(Ui.round(this, Ui.CARD, 12));
        bar.setPadding(dp(3), dp(3), dp(3), dp(3));
        tabs = new TextView[] {Ui.label(this, "牌組", 15, Ui.TEXT), Ui.label(this, "紀錄", 15, Ui.DIM)};
        for (int i = 0; i < tabs.length; i++) {
            int which = i;
            tabs[i].setGravity(Gravity.CENTER);
            tabs[i].setOnClickListener(v -> showTab(which));
            tabs[i].setMinHeight(dp(36));       // 字放大時跟著長高
            tabs[i].setPadding(dp(4), dp(4), dp(4), dp(4));
            bar.addView(tabs[i], new LinearLayout.LayoutParams(0, -2, 1));
        }
        LinearLayout.LayoutParams barAt = params(-1, -2);
        barAt.setMargins(dp(16), 0, dp(16), 0);
        upper.addView(bar, barAt);

        FrameLayout content = new FrameLayout(this);
        pages = new View[] {deckPage(), logPage()};
        for (View page : pages) {
            content.addView(page);
        }
        upper.addView(content, new LinearLayout.LayoutParams(-1, 0, 1));
        LinearLayout.LayoutParams upperAt = new LinearLayout.LayoutParams(-1, 0, 1);
        upperAt.gravity = Gravity.CENTER_HORIZONTAL;
        root.addView(upper, upperAt);
        root.addView(bottom());
        setContentView(root);
    }

    private View header() {
        LinearLayout head = new LinearLayout(this);
        head.setGravity(Gravity.CENTER_VERTICAL);
        head.setPadding(dp(16), dp(8), dp(16), dp(8));
        head.setMinimumHeight(dp(60));
        ImageView icon = new ImageView(this);
        icon.setImageResource(R.drawable.icon);
        head.addView(icon, params(dp(34), dp(34)));
        TextView title = Ui.bold(Ui.label(this, getString(R.string.app_name), 20, Ui.TEXT));
        title.setPadding(dp(10), 0, dp(8), 0);
        title.setSingleLine();
        title.setEllipsize(TextUtils.TruncateAt.END);
        head.addView(title, new LinearLayout.LayoutParams(0, -2, 1));

        LinearLayout capsule = new LinearLayout(this);
        capsule.setGravity(Gravity.CENTER_VERTICAL);
        capsule.setPadding(dp(12), dp(6), dp(12), dp(6));
        dot = new View(this);
        capsule.addView(dot, params(dp(8), dp(8)));
        pill = Ui.label(this, "", 13, Ui.TEXT);
        pill.setPadding(dp(6), 0, 0, 0);
        pill.setSingleLine();
        capsule.addView(pill);
        head.addView(capsule);
        return head;
    }

    private View deckPage() {
        LinearLayout list = column();
        list.setPadding(dp(16), dp(14), dp(16), dp(16));

        LinearLayout warn = column();
        GradientDrawable back = Ui.round(this, Ui.alpha(Ui.WARN, 0.10f), 14);
        back.setStroke(dp(1), Ui.WARN);
        warn.setBackground(back);
        warn.setPadding(dp(14), dp(12), dp(14), dp(6));
        accessTitle = Ui.bold(Ui.label(this, "", 15, Ui.TEXT));
        warn.addView(accessTitle);
        accessText = Ui.label(this, "", 13, Ui.TEXT);
        warn.addView(accessText, below(4));
        TextView help = Ui.label(this, "按不開、顯示受限制？", 12, Ui.ACCENT);
        help.setPadding(0, dp(10), 0, dp(10));
        help.setOnClickListener(v -> {
            openAppInfo();
            toast("右上角 ⋮ → 允許受限制的設定，再回來開一次");
        });
        warn.addView(help, params(-1, -2));
        LinearLayout.LayoutParams warnAt = params(-1, -2);
        warnAt.bottomMargin = dp(14);
        list.addView(warn, warnAt);
        accessCard = warn;

        list.addView(Ui.label(this, "骰子順序要跟遊戲底下那排一樣", 13, Ui.DIM));
        grid = column();
        list.addView(grid);

        LinearLayout options = card();
        option(options, "只辨識一次，不點", "印出讀到的盤面，確認有沒有讀對", "dry");
        options.addView(line());
        option(options, "練習模式自動加 SP", "合作對戰不受影響", "practiceSp");
        options.addView(line());
        LinearLayout battery = row(options, "允許在背景執行", "");
        batteryNote = (TextView) ((LinearLayout) battery.getChildAt(0)).getChildAt(1);
        battery.addView(Ui.label(this, "›", 22, Ui.DIM));
        battery.setOnClickListener(v -> openBattery());
        if (maker.name != null) {
            options.addView(line());
            LinearLayout row = row(options, maker.name + "手機還要設這個", "不設的話，跑到一半可能被手機關掉");
            row.addView(Ui.label(this, "›", 22, Ui.DIM));
            row.setOnClickListener(v -> new AlertDialog.Builder(this)
                    .setTitle(maker.name + "手機還要設這個")
                    .setMessage(maker.steps)
                    .setPositiveButton("去設定", (d, which) -> openAppInfo())
                    .setNegativeButton("知道了", null)
                    .show());
        }
        list.addView(options, below(16));

        ScrollView page = new ScrollView(this);
        page.setVerticalScrollBarEnabled(false);
        page.addView(list);
        return page;
    }

    /** 選項卡的一列：左邊標題和說明，右邊自己再加東西。 */
    private LinearLayout row(LinearLayout parent, String title, String note) {
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(dp(14), dp(12), dp(14), dp(12));
        row.setBackground(Ui.ripple());
        LinearLayout words = column();
        words.addView(Ui.label(this, title, 15, Ui.TEXT));
        words.addView(Ui.label(this, note, 12, Ui.DIM), below(2));
        LinearLayout.LayoutParams at = new LinearLayout.LayoutParams(0, -2, 1);
        at.rightMargin = dp(10);
        row.addView(words, at);
        parent.addView(row);
        return row;
    }

    /** 會記住的開關，整列都能按。 */
    private void option(LinearLayout parent, String title, String note, String key) {
        LinearLayout row = row(parent, title, note);
        Switch s = new Switch(this);
        int[][] states = {{android.R.attr.state_checked}, {}};
        s.setThumbTintList(new ColorStateList(states, new int[] {Ui.ACCENT, Ui.DIM}));
        s.setTrackTintList(new ColorStateList(states, new int[] {Ui.ACCENT, Ui.DIM}));
        s.setChecked(prefs.getBoolean(key, false));
        s.setClickable(false);
        s.setFocusable(false);
        s.setOnCheckedChangeListener((v, on) -> prefs.edit().putBoolean(key, on).apply());
        row.addView(s);
        row.setOnClickListener(v -> s.toggle());
    }

    private View logPage() {
        LinearLayout box = card();
        LinearLayout top = new LinearLayout(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        fullStatus = Ui.label(this, "", 14, Ui.TEXT);
        fullStatus.setMaxLines(2);
        fullStatus.setEllipsize(TextUtils.TruncateAt.END);
        fullStatus.setPadding(dp(14), dp(10), dp(8), dp(10));
        top.addView(fullStatus, new LinearLayout.LayoutParams(0, -2, 1));
        TextView share = Ui.bold(Ui.label(this, "分享", 14, Ui.ACCENT));
        share.setPadding(dp(14), dp(14), dp(14), dp(14));
        share.setBackground(Ui.ripple());
        share.setOnClickListener(v -> share());
        top.addView(share);
        box.addView(top);
        box.addView(line());

        FrameLayout area = new FrameLayout(this);
        logScroll = new ScrollView(this);
        logText = Ui.label(this, "", 11, Ui.TEXT);
        logText.setTypeface(Typeface.MONOSPACE);
        logText.setLineSpacing(0, 1.15f);
        logText.setPadding(dp(12), dp(10), dp(12), dp(10));
        // 排版時的捲動不算使用者捲的：從全螢幕的遊戲切回來，高度會先變大再變小
        logScroll.setOnScrollChangeListener((v, x, y, ox, oy) -> {
            if (!v.isInLayout()) {
                follow = !v.canScrollVertically(1);
            }
        });
        logScroll.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> {
            if (follow) {
                logScroll.scrollTo(0, logText.getHeight());
            }
        });
        logScroll.addView(logText);
        area.addView(logScroll);
        logEmpty = Ui.label(this, "還沒有紀錄", 13, Ui.DIM);
        area.addView(logEmpty, new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER));
        box.addView(area, new LinearLayout.LayoutParams(-1, 0, 1));

        FrameLayout page = new FrameLayout(this);
        page.setPadding(dp(16), dp(10), dp(16), dp(10));
        page.addView(box);
        return page;
    }

    private View bottom() {
        LinearLayout box = column();
        box.setBackgroundColor(Ui.CARD);
        box.addView(line());
        main = Ui.bold(Ui.label(this, "", 18, Ui.TEXT));
        main.setGravity(Gravity.CENTER);
        main.setOnClickListener(v -> press());
        main.setMinHeight(dp(56));
        main.setPadding(dp(12), dp(8), dp(12), dp(8));
        LinearLayout inner = narrow();
        LinearLayout.LayoutParams at = params(-1, -2);
        at.setMargins(dp(16), dp(12), dp(16), 0);
        inner.addView(main, at);
        TextView hint = Ui.label(this, "音量下鍵也能停；離開遊戲會自動暫停", 12, Ui.DIM);
        hint.setGravity(Gravity.CENTER);
        hint.setPadding(dp(16), dp(8), dp(16), dp(10));
        inner.addView(hint);
        LinearLayout.LayoutParams innerAt = params(-1, -2);
        innerAt.gravity = Gravity.CENTER_HORIZONTAL;
        box.addView(inner, innerAt);
        return box;
    }

    private void showTab(int which) {
        tab = which;
        for (int i = 0; i < tabs.length; i++) {
            boolean on = i == which;
            tabs[i].setTextColor(on ? Ui.TEXT : Ui.DIM);
            tabs[i].setBackground(on ? Ui.round(this, Ui.CARD2, 10) : null);
            tabs[i].setSelected(on);
            // 藏起來也照樣排版，紀錄的捲動位置才算得準
            pages[i].setVisibility(on ? View.VISIBLE : View.INVISIBLE);
        }
    }

    private Step step() {
        if (RunService.running) {
            return RunService.stopReason().isEmpty() ? Step.STOP : Step.STOPPING;
        }
        if (!ready) {
            return prepareError.isEmpty() || preparing ? Step.PREPARING : Step.RETRY;
        }
        if (TouchService.self == null) {
            return Step.ACCESS;
        }
        return selected() ? Step.START : Step.PICK;
    }

    private void press() {
        // 照按鈕上寫的做：剛好跑完時按到「停止」，不能變成又開始
        switch (shownStep) {
            case RETRY:
                prepare(getApplicationContext());
                break;
            case ACCESS:
                openAccessibility();
                break;
            case START:
                begin();
                break;
            case STOP:
                RunService.stop("按了停止");
                break;
            default:
                break;
        }
        refresh();
    }

    private void refresh() {
        if (ready && !decksShown) {
            showDecks();
        }
        Step step = step();
        if (step != shownStep) {                // 沒變就不重設，漣漪才不會被打斷
            shownStep = step;
            main.setText(step.text);
            main.setTextColor(step.front);
            main.setBackground(Ui.ripple(Ui.round(this, step.back, 16)));
            main.setEnabled(step.enabled);
        }
        refreshAccess();
        refreshStatus();
        refreshLog();
    }

    private void refreshAccess() {
        boolean off = TouchService.self == null;
        accessCard.setVisibility(off ? View.VISIBLE : View.GONE);
        if (!off || !accessOn) {
            accessOffAt = 0;
        } else if (accessOffAt == 0) {
            accessOffAt = SystemClock.elapsedRealtime();
        }
        boolean stuck = accessOffAt != 0 && SystemClock.elapsedRealtime() - accessOffAt > 3000;
        String title = stuck ? "點擊權限要重開一次" : "先開啟點擊權限";
        if (!title.contentEquals(accessTitle.getText())) {
            accessTitle.setText(title);
            accessText.setText(stuck ? "設定裡是開的，但手機沒有讓它跑。把它關掉再打開；還是不行就重新開機。"
                    : "在無障礙的「" + maker.serviceList + "」裡打開「RD手機版」，腳本才能幫你點。");
        }
    }

    /** 系統設定裡的清單有沒有我們（縮寫和完整寫法都算）。 */
    private boolean accessEnabled() {
        String list = Settings.Secure.getString(getContentResolver(),
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
        if (list == null) {
            return false;
        }
        ComponentName me = new ComponentName(this, TouchService.class);
        for (String s : list.split(":")) {
            if (me.equals(ComponentName.unflattenFromString(s))) {
                return true;
            }
        }
        return false;
    }

    private boolean batteryFree() {
        PowerManager p = getSystemService(PowerManager.class);
        return p.isIgnoringBatteryOptimizations(getPackageName());
    }

    private void refreshStatus() {
        boolean running = RunService.running;
        boolean failed = !ready && !prepareError.isEmpty();
        String last = RunService.status;
        String word;
        String full;
        int color;
        if (running) {
            long s = (SystemClock.elapsedRealtime() - RunService.startedAt) / 1000;
            word = "執行中 " + (s < 3600
                    ? String.format(Locale.ROOT, "%02d:%02d", s / 60, s % 60)
                    : String.format(Locale.ROOT, "%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60));
            full = last;
            color = Ui.OK;
        } else if (failed) {
            word = "出錯了";
            full = "準備檔案失敗：" + prepareError;
            color = Ui.BAD;
        } else if (!ready) {
            word = "準備中";
            full = "正在準備檔案…";
            color = Ui.WARN;
        } else if (last.startsWith("出錯") || last.startsWith("開始失敗") || last.startsWith("找不到")) {
            word = "出錯了";
            full = last;
            color = Ui.BAD;
        } else if (TouchService.self == null) {
            word = "需要權限";
            full = last.isEmpty() ? "還沒開點擊權限" : last;
            color = Ui.WARN;
        } else if (!last.isEmpty()) {
            word = "已停止";
            full = last;
            color = Ui.DIM;
        } else {
            word = "可以開始";
            full = "可以開始了";
            color = Ui.OK;
        }
        if (!word.contentEquals(pill.getText())) {
            pill.setText(word);
            pill.setTextColor(color);
            dot.setBackground(Ui.round(this, color, 4));
            ((View) pill.getParent()).setBackground(Ui.round(this, Ui.alpha(color, 0.16f), 100));
        }
        if (!full.contentEquals(fullStatus.getText())) {
            fullStatus.setText(full);
        }
    }

    private void refreshLog() {
        int version = RunLog.version();
        if (version == shownVersion) {
            return;
        }
        shownVersion = version;
        String tail = RunLog.tail(300);
        logText.setText(colored(tail));
        logEmpty.setVisibility(tail.isEmpty() ? View.VISIBLE : View.GONE);
    }

    private static CharSequence colored(String log) {
        SpannableStringBuilder out = new SpannableStringBuilder();
        for (String s : log.split("\n")) {
            if (out.length() > 0) {
                out.append('\n');
            }
            int at = out.length();
            out.append(s);
            int color = Ui.TEXT;
            if (s.contains("出錯") || s.contains("Traceback") || s.contains("Error")) {
                color = Ui.BAD;
            } else if (s.contains("警告") || s.contains("暫停")) {
                color = Ui.WARN;
            } else if (s.contains("停止") || s.contains("繼續") || s.contains("跑完")) {
                color = Ui.ACCENT;
            }
            if (color != Ui.TEXT) {
                out.setSpan(new ForegroundColorSpan(color), at, out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            }
            if (TIME.matcher(s).find()) {     // 後加的蓋掉整行的顏色
                out.setSpan(new ForegroundColorSpan(Ui.DIM), at, at + 8, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            }
        }
        return out;
    }

    private void showDecks() {
        decksShown = true;
        File data = new File(getFilesDir(), "data");
        String[] names = new File(data, "decks").list((d, n) -> n.endsWith(".json"));
        if (names == null) {
            return;
        }
        Arrays.sort(names);
        LinearLayout row = null;
        // 很窄或字放很大時一排一張，兩張擠在一起骰子會看不清楚
        Configuration config = getResources().getConfiguration();
        int columns = config.screenWidthDp < 360 || config.fontScale > 1.3f ? 1 : 2;
        for (int i = 0; i < names.length; i++) {
            if (i % columns == 0) {
                row = new LinearLayout(this);
                row.setBaselineAligned(false);
                grid.addView(row, below(10));
            }
            DeckCard c = deckCard(data, names[i]);
            LinearLayout.LayoutParams at = new LinearLayout.LayoutParams(0, -1, 1);
            at.leftMargin = i % columns == 0 ? 0 : dp(10);
            row.addView(c.view, at);
            cards.add(c);
        }
        if (names.length % columns == 1) {        // 落單的那張不要變兩倍寬
            LinearLayout.LayoutParams at = new LinearLayout.LayoutParams(0, 0, 1);
            at.leftMargin = dp(10);
            row.addView(new View(this), at);
        }
        mark();
    }

    private DeckCard deckCard(File data, String file) {
        DeckCard c = new DeckCard();
        c.deck = file.substring(0, file.length() - 5);
        c.back = Ui.round(this, Ui.CARD, 14);

        int paren = c.deck.indexOf('（');
        String name = paren < 0 ? c.deck : c.deck.substring(0, paren);
        String note = paren < 0 ? " " : c.deck.substring(paren + 1).replace("）", "");

        LinearLayout body = column();
        body.setPadding(dp(12), dp(12), dp(12), dp(12));
        TextView title = Ui.bold(Ui.label(this, name, 16, Ui.TEXT));
        title.setSingleLine();
        title.setEllipsize(TextUtils.TruncateAt.END);
        title.setPadding(0, 0, dp(20), 0);      // 右上角留給打勾
        if (paren < 0) {
            title.setTranslationY(dp(9));       // 沒有第二行字：放中間，骰子照樣跟旁邊那張對齊
        }
        body.addView(title);
        TextView sub = Ui.label(this, note, 12, Ui.DIM);
        sub.setSingleLine();
        sub.setEllipsize(TextUtils.TruncateAt.END);
        body.addView(sub, below(2));

        LinearLayout dice = new LinearLayout(this);
        try {
            String json = new String(Files.readAllBytes(new File(data, "decks/" + file).toPath()),
                    StandardCharsets.UTF_8);
            JSONArray list = new JSONObject(json).getJSONArray("dice");
            for (int i = 0; i < list.length(); i++) {
                LinearLayout.LayoutParams at = new LinearLayout.LayoutParams(0, -2, 1);
                at.leftMargin = i == 0 ? 0 : dp(4);
                dice.addView(Ui.dieView(this, new File(data, "templates"), list.getString(i)), at);
            }
        } catch (IOException | JSONException e) {
            RunLog.add("牌組讀不到：" + c.deck + "（" + e + "）");
        }
        body.addView(dice, below(8));

        TextView check = Ui.bold(Ui.label(this, "✓", 11, Ui.INK));
        check.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 11);       // 圈是固定大小，字不跟著放大
        check.setGravity(Gravity.CENTER);
        check.setIncludeFontPadding(false);
        check.setBackground(Ui.round(this, Ui.ACCENT, 9));
        check.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        c.check = check;

        FrameLayout view = new FrameLayout(this);
        view.setBackground(Ui.ripple(c.back));
        view.addView(body);
        FrameLayout.LayoutParams corner = new FrameLayout.LayoutParams(dp(18), dp(18), Gravity.TOP | Gravity.END);
        corner.setMargins(0, dp(8), dp(8), 0);
        view.addView(check, corner);
        view.setOnClickListener(v -> {
            prefs.edit().putString("deck", c.deck).apply();
            mark();
            refresh();
        });
        c.view = view;
        return c;
    }

    private boolean selected() {
        String deck = prefs.getString("deck", "");
        for (DeckCard c : cards) {
            if (c.deck.equals(deck)) {
                return true;
            }
        }
        return false;
    }

    /** 只改顏色，不換掉底，漣漪才會跑完。 */
    private void mark() {
        String deck = prefs.getString("deck", "");
        for (DeckCard c : cards) {
            boolean on = c.deck.equals(deck);
            c.back.setColor(on ? Ui.mix(Ui.ACCENT, Ui.CARD, 0.14f) : Ui.CARD);
            c.back.setStroke(dp(on ? 2 : 1), on ? Ui.ACCENT : Ui.LINE);
            c.check.setVisibility(on ? View.VISIBLE : View.GONE);
            c.view.setSelected(on);
            c.view.setContentDescription(on ? c.deck + "，已選" : c.deck);
        }
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_LONG).show();
    }

    /** 開別的畫面。精簡過的系統（例如雲手機）可能沒有那一頁，不能閃退。 */
    private boolean open(Intent i) {
        try {
            startActivity(i);
            return true;
        } catch (ActivityNotFoundException | SecurityException e) {
            RunLog.add("打不開畫面：" + i.getAction() + "（" + e + "）");
            return false;
        }
    }

    private void openAccessibility() {
        // 支援的手機會直接捲到並標出本 App，不支援的會忽略
        String key = ":settings:fragment_args_key";
        String me = new ComponentName(this, TouchService.class).flattenToString();
        Bundle args = new Bundle();
        args.putString(key, me);
        if (!open(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)
                .putExtra(key, me)
                .putExtra(":settings:show_fragment_args", args))) {
            toast("打不開無障礙設定，請自己到手機的「設定」裡找");
        }
    }

    private void openAppInfo() {
        if (!open(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                Uri.parse("package:" + getPackageName())))) {
            toast("打不開設定頁，請自己到手機的「設定」裡找");
        }
    }

    @SuppressLint("BatteryLife")
    private void openBattery() {
        if (!batteryFree() && open(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                Uri.parse("package:" + getPackageName())))) {
            return;
        }
        if (!open(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))) {
            openAppInfo();
        }
    }

    private void begin() {
        if (!selected()) {
            toast("先選一副牌組");
            return;
        }
        // 只辨識也要：不然不知道遊戲在不在最前面
        if (TouchService.self == null) {
            toast("先開點擊權限（無障礙）");
            openAccessibility();
            return;
        }
        if (getPackageManager().getLaunchIntentForPackage(GAME) == null) {
            toast("手機上沒裝 Random Dice");
            return;
        }
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, ASK_NOTIFY);
        } else {
            askCapture();
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        // 拒絕通知也照樣能跑。空的結果代表被打斷了
        if (code == ASK_NOTIFY && results.length > 0) {
            askCapture();
        }
    }

    private void askCapture() {
        MediaProjectionManager m = getSystemService(MediaProjectionManager.class);
        if (m == null) {
            noCapture("沒有 MediaProjectionManager");
            return;
        }
        try {
            Intent i = Build.VERSION.SDK_INT >= 34
                    ? m.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
                    : m.createScreenCaptureIntent();
            startActivityForResult(i, ASK_CAPTURE);
        } catch (ActivityNotFoundException | SecurityException e) {
            noCapture(e.toString());
            return;
        }
        if (Build.VERSION.SDK_INT >= 34) {      // 手機廠商可能還是會讓人選
            toast("要選「整個螢幕」，不要選單一應用程式");
        }
    }

    private void noCapture(String why) {
        RunLog.add("這台手機的系統不支援錄螢幕（" + why + "）");
        toast("這台手機的系統不支援錄螢幕");
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request != ASK_CAPTURE) {
            return;
        }
        if (result != RESULT_OK || data == null) {
            toast("沒同意錄螢幕，不能開始");
            return;
        }
        String deck = prefs.getString("deck", "");
        String args = (prefs.getBoolean("dry", false) ? "--dry " : "")
                + (prefs.getBoolean("practiceSp", false) ? "--practice-sp" : "");
        startForegroundService(new Intent(this, RunService.class)
                .putExtra(RunService.EXTRA_CODE, result)
                .putExtra(RunService.EXTRA_DATA, data)
                .putExtra(RunService.EXTRA_DECK, deck)
                .putExtra(RunService.EXTRA_ARGS, args));
        showTab(1);
        Intent game = getPackageManager().getLaunchIntentForPackage(GAME);
        if (game != null && !open(game)) {
            toast("打不開遊戲，請自己切過去");
        }
    }

    private void share() {
        Intent send = new Intent(Intent.ACTION_SEND)
                .setType("text/plain")
                .putExtra(Intent.EXTRA_TEXT, RunLog.tailBytes(100_000));
        if (!open(Intent.createChooser(send, "分享紀錄"))) {
            toast("這台手機打不開分享");
        }
    }

    /** 第一次開或版本不同時，在背景把 assets/data.zip 解開。 */
    private static void prepare(Context context) {
        if (ready || preparing) {
            return;
        }
        preparing = true;
        prepareError = "";
        new Thread(() -> {
            try {
                unpack(context);
                ready = true;
            } catch (IOException | RuntimeException e) {
                prepareError = String.valueOf(e.getMessage());
                RunLog.add(Log.getStackTraceString(e));
            } finally {
                preparing = false;
            }
        }, "rdbot-unpack").start();
    }

    private static void unpack(Context context) throws IOException {
        String want;
        try (BufferedReader in = new BufferedReader(new InputStreamReader(
                context.getAssets().open("data.txt"), StandardCharsets.UTF_8))) {
            want = String.valueOf(in.readLine()).trim();
        }
        File dir = new File(context.getFilesDir(), "data");
        File version = new File(dir, ".version");
        if (version.isFile()
                && want.equals(new String(Files.readAllBytes(version.toPath()), StandardCharsets.UTF_8))) {
            return;
        }
        Files.deleteIfExists(version.toPath());
        for (String name : new String[] {"templates", "templates_boss", "templates_phone", "decks"}) {
            delete(new File(dir, name));        // logs 留著
        }
        String root = dir.getCanonicalPath() + File.separator;
        byte[] chunk = new byte[65536];
        try (InputStream raw = context.getAssets().open("data.zip");
             ZipInputStream zip = new ZipInputStream(raw)) {
            for (ZipEntry e; (e = zip.getNextEntry()) != null; ) {
                File f = new File(dir, e.getName());
                if (!f.getCanonicalPath().startsWith(root)) {
                    throw new IOException("壓縮檔路徑怪怪的：" + e.getName());
                }
                if (e.isDirectory()) {
                    continue;
                }
                File parent = f.getParentFile();
                if (!parent.isDirectory() && !parent.mkdirs()) {
                    throw new IOException("建不了資料夾：" + parent);
                }
                try (OutputStream out = new FileOutputStream(f)) {
                    for (int n; (n = zip.read(chunk)) > 0; ) {
                        out.write(chunk, 0, n);
                    }
                }
            }
        }
        Files.write(version.toPath(), want.getBytes(StandardCharsets.UTF_8));
    }

    private static void delete(File f) throws IOException {
        File[] children = f.listFiles();
        if (children != null) {
            for (File c : children) {
                delete(c);
            }
        }
        Files.deleteIfExists(f.toPath());
    }
}
