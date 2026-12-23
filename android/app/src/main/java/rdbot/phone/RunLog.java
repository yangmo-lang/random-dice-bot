package rdbot.phone;

import android.util.Log;

import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayDeque;
import java.util.Date;
import java.util.Iterator;
import java.util.Locale;

/** 最近 3000 行紀錄，哪個執行緒都可以寫。version 有變，畫面才需要重畫。 */
final class RunLog {
    private static final int MAX = 3000;
    private static final ArrayDeque<String> lines = new ArrayDeque<>();
    private static int version;

    private RunLog() {
    }

    static synchronized void add(String line) {
        Log.i("rdbot", line);               // 接電腦時也能用 logcat 看
        lines.addLast(line);
        while (lines.size() > MAX) {
            lines.removeFirst();
        }
        version++;
    }

    /** 前面加上時間，格式跟腳本自己的紀錄一樣。 */
    static void addTimed(String line) {
        add(new SimpleDateFormat("HH:mm:ss ", Locale.ROOT).format(new Date()) + line);
    }

    static synchronized int version() {
        return version;
    }

    /** 最後 n 行。 */
    static synchronized String tail(int n) {
        StringBuilder b = new StringBuilder();
        int skip = lines.size() - n;
        for (String s : lines) {
            if (skip-- > 0) {
                continue;
            }
            b.append(s).append('\n');
        }
        return b.toString();
    }

    /** 最後面、UTF-8 大小不超過 max 的整行。 */
    static synchronized String tailBytes(int max) {
        int size = 0;
        int n = 0;
        for (Iterator<String> it = lines.descendingIterator(); it.hasNext(); n++) {
            size += it.next().getBytes(StandardCharsets.UTF_8).length + 1;
            if (size > max) {
                break;
            }
        }
        return tail(n);
    }
}
