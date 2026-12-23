package rdbot.phone;

import java.util.Locale;

/** 各廠牌不一樣的地方：額外的省電設定怎麼開、無障礙清單裡那一區叫什麼。 */
final class Maker {
    final String name;          // 沒有額外省電機制的廠牌是 null
    final String steps;
    final String serviceList;

    private static final String DOWNLOADED = "已下載的應用程式";
    private static final String UNSURE = "已下載的應用程式（或已安裝的服務）";
    private static final String VARIES = "\n\n名稱每個版本可能不太一樣，找類似的就可以。";

    private Maker(String name, String steps, String serviceList) {
        this.name = name;
        this.steps = steps == null ? null : steps + VARIES;
        this.serviceList = serviceList;
    }

    static Maker of(String manufacturer, String brand) {
        String s = (manufacturer + " " + brand).toLowerCase(Locale.ROOT);
        if (s.contains("xiaomi") || s.contains("redmi") || s.contains("poco")) {
            return new Maker(s.contains("poco") ? "POCO" : s.contains("redmi") ? "Redmi" : "小米",
                    "1. App 資訊 → 省電策略，選「無限制」\n"
                            + "2. 打開「自動啟動」\n"
                            + "3. 在最近工作畫面把 RD手機版 鎖定",
                    DOWNLOADED);
        }
        if (s.contains("samsung")) {
            return new Maker("三星",
                    "設定 → 電池 → 背景使用限制 → 「永不休眠的應用程式」加入 RD手機版",
                    "已安裝的應用程式");
        }
        if (s.contains("oppo") || s.contains("realme") || s.contains("oneplus")) {
            return new Maker(s.contains("oneplus") ? "OnePlus" : s.contains("realme") ? "realme" : "OPPO",
                    "1. App 資訊 → 電池用量 → 打開「允許背景活動」和「允許自動啟動」\n"
                            + "2. 在最近工作畫面把 RD手機版 鎖定",
                    UNSURE);
        }
        if (s.contains("vivo") || s.contains("iqoo")) {
            return new Maker(s.contains("iqoo") ? "iQOO" : "vivo",
                    "1. 設定 → 電池 → 背景耗電管理，允許 RD手機版\n"
                            + "2. 允許自動啟動",
                    UNSURE);
        }
        if (s.contains("huawei") || s.contains("honor")) {
            return new Maker(s.contains("honor") ? "榮耀" : "華為",
                    "設定 → 電池 → 應用程式啟動 → RD手機版 改成手動管理，三項都打開",
                    UNSURE);
        }
        return new Maker(null, null, DOWNLOADED);
    }
}
