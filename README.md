# Random Dice 合作模式排版腳本

雷電模擬器（540×960）＋ Python ＋ ADB。只負責**排版面**，升 7 星交給隊友。

> ⚠️ 自動操作遊戲違反 Random Dice 使用條款，有被停權的風險。
> 本專案僅供研究與個人學習，使用後果自負。

## 內容
| 檔案 | 作用 |
|---|---|
| `bot.py` | 通用主迴圈：辨識盤面 → 巨石觸發／召喚／合成／分解／魔劍／升級（月劍扭、月劍魂用） |
| `juniu.py` | 巨扭專用主程式（長時間掛機）：重用 bot.py 的辨識與規劃，排好後進維持期（只留巨石觸發與 boss），45 回合後錄影到 `logs/late/`。啟動器選巨扭時跑這支 |
| `daozhuan.py` | 倒轉殺專用主程式（暗殺、回音、小丑、時光、轉移）：養盤 → 時光存檔 → 爆發合暗殺殺隊友 → 召回還原；決策是純函式／純類別（`tests/sim_rewind.py` 迷你遊戲模擬器可離線驗證）。啟動器選倒轉殺時跑這支 |
| `recover.py` | 斷線／當機恢復 `Watchdog`：畫面凍結、adb 無回應、雷電沒在跑、遊戲不在前景 → 重開遊戲或雷電（bot.py、juniu.py 每輪呼叫） |
| `sim.py` | 離線模擬器：拿錄影資料夾（如 `mon4/`）的畫面當截圖、虛擬時鐘，跑 juniu 或 bot 主迴圈，不碰雷電、不連 adb |
| `tests/` | 離線測試（`test_recover.py`、`test_juniu.py`、`test_trigger.py`、`test_rules.py`、`test_wave_infer.py`、`test_daozhuan.py`），不碰模擬器 |
| `core.py` | ADB、點擊（常駐 `monkey`，2 ms）、截圖（直接擷取雷電視窗，13 ms、不漏記憶體） |
| `vision.py`、`pips.py` | 模板比對辨識骰子種類與點數（含磁碟快取加速啟動） |
| `launcher.py`、`啟動器.bat` | 圖形啟動器（選牌組、模式） |
| `optimize_ld.py` | 雷電模擬器 9 省資源最佳化（停用背景冗餘套件、調整記憶體上限／鎖視窗，支援 `--restore` 一鍵還原） |
| `restart_practice.py`、`collect*.py`、`setup_layout.py`、`boulder_test.py` | 練習模式工具、模板收集、巨石實驗 |
| `decks/*.json` | 牌組設定：骰子、目標版面、參數 |
| `templates/`、`templates_boss/` | 辨識用模板 |
| `巨扭流程.md` | 巨扭每一輪的流程與實測結論 |
| `倒轉殺流程.md` | 倒轉殺機制表、流程、參數、未驗證事項 |

## 牌組
- **巨扭**：巨石、扭曲、轉換、小丑、魔劍
- **巨扭（旋律）**：巨石、扭曲、旋律、小丑、魔劍（3 扭曲＋永久留 1 旋律刷藍巨石至場上剩 ≤4 紅＋11 巨石；啟動器一樣自動跑 `juniu.py`）
- **倒轉殺（有特性／無特性）**：暗殺、回音、小丑、時光、轉移（合作殺隊友盤面用；啟動器自動跑 `daozhuan.py`，暗殺有無「目標瞄準」特性各一個牌組檔）
- **月劍魂**：聖劍、月、搜魂、雪球、狙擊鏡（排完自動停止）
- **月劍扭（二月三扭／三月二扭）**：月亮特性決定 2／3 顆月，排完自動停止

## 使用
```powershell
pip install numpy pillow psutil
python -X utf8 launcher.py          # 或雙擊 啟動器.bat
python -X utf8 juniu.py             # 巨扭專用主程式（直接跑）
python -X utf8 bot.py --deck 月劍魂  # 其他牌組用通用主程式
python -X utf8 sim.py compare mon4  # 離線模擬：用錄影比較 juniu 與 bot 的 boss 判斷
```
需求：雷電 9、ADB 偵錯開啟本地連線（`127.0.0.1:5555`）、**雷電視窗保持 100% 大小**（畫面 540×960，不要最小化），否則截圖退回 ADB，雷電主機端會慢慢漏記憶體。

## 重點實測（2026-12）
- 雷電每次 Android `screencap` 漏約 2.3 MB 記憶體 → 改擷取視窗。
- `input tap/swipe` 每次約 300 ms → 常駐 `monkey` 後 2–75 ms。
- 巨石觸發換位率約 50%，拖曳快慢不影響；同點數觸發不會合成。
- boss：靠路面背景相減偵測出生、扭曲範圍；合作第 3 隻（第 15 回合）是騎士，出生約 1 秒就轉盤面，要立刻放巨石。
- 45 回合後每 2 回合一次雙 boss，上方顯示只剩一顆圓點。

## 省資源
- 讀盤面加格子快取：畫面沒變的格子沿用上次結果；`templates/` 預計算矩陣自動快取加速啟動。
- bot 低於標準優先權＋Windows 效率模式（不對雷電強制綁核或降級核心優先權，避免混合架構 CPU 造成 VM 死當或斷線）。
- 雷電建議 30 FPS、2 核心、3072 MB 記憶體、ASTC 開啟；視窗維持 100%（畫面 540×960，可鎖定視窗、可被蓋住、不要最小化）。可用 `python -X utf8 optimize_ld.py --apply-config --restart` 一鍵最佳化（`--restore` 可還原）。

## 注意
- 座標、顏色門檻都是在 540×960 的雷電上量的；換解析度需重新校正。
- `templates_boss/path_bg_coop.png` 只保留怪物路線區域，其餘已塗黑。
