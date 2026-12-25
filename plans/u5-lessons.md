# U5 教訓蒸餾：PITFALLS 與 TODOS 盤點、三個 guard

基線 a040a3ad，2026-12-24。範圍：`docs/PITFALLS.md` 全部 260 條（交接寫 249，索引現值為 260）與 `TODOS.md` 的高價值缺陷類。成果未提交。

## 1. 盤點結果

每條剛好歸一類，260 條加總相符。欄位意義：

- **新 guard**：本軌新增或補齊的守衛涵蓋。
- **既有 guard**：已有靜態或執行期守衛（第 4 節列名）。
- **有測試名**：條目本文點名了測試；只代表那個案例被釘住，不代表整類被擋。
- **可寫未做**：可機械判斷，但本軌量測後決定不做（第 3 節）。
- **僅文件**：需要語意判斷，或只是第三方行為的事實，靜態規則會誤報。

| 類別 | 條數 | 新 guard | 既有 guard | 有測試名 | 可寫未做 | 僅文件 |
|---|---|---|---|---|---|---|
| MuPDF 例外型別 | 3 | 3 | 0 | 0 | 0 | 0 |
| 讀取或序列化改到活文件 | 11 | 0 | 4 | 4 | 0 | 3 |
| 安全、加密、殘留內容 | 16 | 0 | 2 | 0 | 0 | 14 |
| 外部 API 未宣告型別 | 1 | 1 | 0 | 0 | 0 | 0 |
| Qt 物件生命週期、執行緒、重入 | 12 | 1 | 1 | 3 | 0 | 7 |
| 座標、旋轉、邊界框 | 13 | 0 | 0 | 2 | 0 | 11 |
| 字型與字符身分 | 16 | 0 | 0 | 1 | 1 | 14 |
| 內容流語法與圖形狀態 | 16 | 0 | 1 | 1 | 1 | 13 |
| 過期狀態、快取鍵、修訂號 | 27 | 0 | 0 | 7 | 0 | 20 |
| 提交、同意與結果語意 | 16 | 0 | 0 | 5 | 0 | 11 |
| 證明與驗證的可信度 | 18 | 0 | 0 | 2 | 0 | 16 |
| 普查與量測工具失真 | 12 | 0 | 0 | 0 | 1 | 11 |
| 測試、工具鏈與開發流程 | 15 | 0 | 3 | 4 | 2 | 6 |
| 介面版面、主題、控制項 | 19 | 0 | 0 | 0 | 0 | 19 |
| 編輯器與文字度量 | 20 | 0 | 0 | 0 | 0 | 20 |
| 分層與 API 契約 | 9 | 0 | 2 | 1 | 0 | 6 |
| PyMuPDF 與第三方行為事實 | 7 | 0 | 0 | 0 | 0 | 7 |
| 圖片、向量與物件操作 | 8 | 0 | 0 | 1 | 0 | 7 |
| 列印與 Windows 平台 | 10 | 0 | 0 | 1 | 0 | 9 |
| 效能與排程 | 11 | 0 | 0 | 0 | 1 | 10 |
| **合計** | **260** | 5 | 13 | 32 | 6 | 204 |

分類由主 session 逐條讀「症狀、原因、修法」的摘要判定，沒有第二人複核。各類的條目行號在附錄。

## 2. 本軌做的三個 guard

| guard | 擋什麼 | 現況 | 對真實舊碼見紅 |
|---|---|---|---|
| `scripts/static_guards/mupdf_errors.py` | `except (RuntimeError, ValueError)` 包住 PyMuPDF 呼叫，看似有處理，實際接不到 `FzErrorBase` | 產品碼剩 2 處，列入只能縮減的名單 | 歷史上兩個刻意修這個錯的提交，前一版都見紅、修後消失：`0d764d5e^`（`page_has_widgets_or_signatures`）與 `a0f8ab86^`（`EditTextCommand.execute`）；兩者提交說明都寫明 `FzErrorBase` 會逸出 |
| `scripts/static_guards/foreign_calls.py` | ctypes 呼叫 Windows API 沒宣告 `restype`／`argtypes`，HANDLE 被截成 32 位元 | 產品碼與 scripts 剩 1 處（安全，已附理由） | 只用種植反例證明。未在本庫歷史找到仍含此錯的產品版本 |
| `scripts/view_leak_ratchet.py` ＋ `scripts/view_leak_ceilings.json` | 測試結束後留下 `PDFView`（TODOS 2026-12-10） | Windows 完整紀錄模式，41 個模組共 467 個不同測試留下視窗，按模組分別設上限 | 單元測試：新模組、超額、空紀錄都失敗 |

執行：`python -m scripts.static_guards [--at <commit>]`；測試在 `test_scripts/test_static_guards.py`、`test_scripts/test_view_leak_ratchet.py`。

為什麼選這三個：同一種錯反覆出現、能由語法判定、目前沒有守衛，而且現行樹幾乎乾淨，所以不會製造噪音。`FzErrorBase` 字樣在產品碼歷史中被約 30 個 commit 增刪過，是最常重複處理的一類。

**已知盲點。** `mupdf-errors` 看不到經由其他包裝函式的呼叫、`getattr(doc, name)()`，也不管完全沒有 `try` 的呼叫；`save`／`tobytes` 這類通用名稱只在接收者名稱以 doc、document、page 結尾時才算；別的物件若有同名方法（例如 `view.get_links()`）會誤報。`foreign-calls` 同樣看不到 `getattr`。`foreign-calls` 以函式名比對宣告，不檢查宣告是否正確或先後順序。`_RETURNS_BOOL` 名單是人工維護。洩漏上限的件數只有在手動跑 `check` 時才比對；差異檔接線後，自動擋下的是「名單外的模組」，名單內模組多洩漏幾個測試只會警告。`lower` 分不出跑完與中途停止的紀錄，只會拒絕空紀錄。

**複審更正。** 初稿說 `04ca2380^` 有 4 處見紅、其中 2 處（`_parse_entry`、`_deref`）後來已修，**這個說法不成立**：那兩處用的是 `doc.xref_object`，PyMuPDF 1.27.1 由 C++ 模組執行，丟的是 `RuntimeError`，原本就接得住。規則已改為 `xref_object` 只需接 `RuntimeError`，並用一個損壞檔的測試釘住各讀取函式實際丟出的型別。`page_xref` 與 `get_cdrawings` 也走 C++ 模組，尚未在損壞檔上實測，目前仍要求 `FzErrorBase`，只可能誤報、不會漏抓。

**複審反例。** 用 25 段手寫程式攻擊兩條靜態規則，修掉 6 項：漏抓 `pymupdf.open` 與 `except*`、誤報函式內與類別內的例外常數、誤報 `docs_settings.save()`、方法清單太短（補約 60 個，產品碼沒有新增違例）。其中 `getattr` 與同名方法兩項未修，列為上述盲點。

**名單上的 2 處不是已證實的產品 bug。** `PDFController.update_toc` 用 4 種損壞的大綱試過，都得到 `ValueError` 或正常完成，沒有重現逸出；`_Walker._invoke` 在前兩個敘述已讀過同一物件。建議一併改掉以維持一致，改法在 `plans/u5-mupdf-errors.diff`，未套用。

## 3. 量過但沒做的候選

| 候選 | 條目行號 | 量測 | 不做的原因 |
|---|---|---|---|
| 字級被 `int()` 截斷 | 244 | 產品碼 0 處（查到的 `int(...size)` 都是檔案大小或像素） | 已無違例；變數名判斷容易誤報 |
| 內容流用 `:g` 輸出科學記號 | 94 | 產品碼 3 處 `:g`，都不是內容流運算元 | 同上；`cm` 已有單一出口 |
| 開檔修復用 `deflate=True` | 833 | 條目已點名測試 | 單點問題，不是一類 |
| `write_text` 把 LF 改成 CRLF | 1004 | 365 處未指定 `newline` | 絕大多數寫暫存檔，靜態規則分不出來 |
| `QTest.qWait` 餓死工作執行緒 | 2090 | 測試碼 12 處 | 只有同時等 `QThread` 才有問題；`test_qt_serial_guard` 已管固定等待後斷言 |
| 在 `tracemalloc` 內計時 | 1503 | 未量 | 只影響基準腳本 |

重播考卷（`scripts/agent_eval/`）沒有新增：上述三類都能寫成可執行守衛，考卷的約束力較弱。

## 4. 既有 guard 涵蓋的條目（不重做）

| PITFALLS 行 | 標題 | guard |
|---|---|---|
| 15 | MuPDF disk errors are `FzErrorSystem`, not `OSError`, and a failed remove replac | `mupdf-errors` |
| 36 | `content_textpage` dirties the live handle on a rotated page | `test_write_guard` |
| 51 | close() only hides a PDFView; an application event filter makes every hidden one | `view-leak` |
| 84 | Module docstring after `from __future__` makes every import E402 | `ruff E402` |
| 424 | Controller activation must be deferred to `activate()` | `test_repo_conventions` |
| 444 | Edit request dataclasses must stay Qt-free | `test_layer_boundaries` |
| 847 | PyMuPDF `doc.save()` defaults `encryption=PDF_ENCRYPT_NONE` — a plain full save  | `test_live_handle_isolation` |
| 1178 | A local pre-commit hook is not durable across clones/worktrees -- pair it with a | `test_pre_commit_device_guard + CI` |
| 1235 | `fitz.Font(<unknown name>)` raises `FzErrorArgument`, not RuntimeError — and kno | `mupdf-errors` |
| 1253 | Dropping the last Python reference to an unparented cross-thread QObject is an a | `test_worker_registry_gate` |
| 1262 | `insert_pdf` strips the SOURCE page's annotation `/P` key — even on whole-docume | `test_live_handle_isolation` |
| 1531 | Untyped ctypes windll call silently truncates GetCurrentProcess's pseudo-handle | `foreign-calls` |
| 1650 | `xref_set_key` array paths are not descendant-dictionary mutation | `test_exact_object_text` |
| 2059 | Qt and HTML presentation must not interpret PDF-controlled strings as markup | `test_message_text_plain / test_font_family_markup_inert` |
| 2109 | `insert_pdf` mutates its SOURCE (strips widget `/P`, dirties it); a serializatio | `test_live_handle_isolation` |
| 2116 | A decrypting read (`encryption=NONE`) of an authenticated encrypted live handle  | `test_live_handle_isolation` |
| 2123 | `xref_object` / `xref_get_key` raise on a slot a sparse xref table does not list | `mupdf-errors` |
| 2200 | Tests wrote the user's real QSettings store (recent files) on Windows | `test_preferences_store_isolation` |

## 5. TODOS 高價值缺陷類

| 缺陷類 | 處置 |
|---|---|
| 361 個測試／38 個模組洩漏 view（WSL 數字） | 本軌：Windows 實測上限與防回升工具；讓守衛直接失敗的接線在 `plans/u5-view-guard.diff` |
| `QTimer.singleShot` 無 context | B7 已做延時類防線（`test_no_controller_timer_with_a_delay_can_outlive_the_view`），依交接不重做；0 ms 類仍未涵蓋，維持 TODOS 現狀 |
| 跨執行緒無 parent 的 `QObject` 解構 | 根因由 U1 負責。執行緒啟動已有 `test_worker_registry_gate`、`test_native_launch_guard`；wrapper 何時釋放無法用單檔 AST 判定，本軌未做 |
| 讀取改寫活文件（旋轉頁） | 已由 `test_write_guard` 釘住並有上限，修正屬文字保真範圍 |
| 子行程讀到真實 QSettings | 需改 `utils/preferences.py`，不在本軌寫入範圍 |

## 6. 需跨軌銜接

- `plans/u5-view-guard.diff`：**未接正式線。** 讓 view 洩漏守衛對名單外模組直接失敗。隔離副本上驗證 35 項通過，包含僅 GUI 守衛豁免時仍攔下視窗洩漏的案例。
- `plans/u5-mupdf-errors.diff`：**未接正式線。** 2 處例外補 `FzErrorBase`。`git apply --check` 通過；套用後須把 `test_static_guards.py` 的 `KNOWN_MUPDF_ERRORS` 清空，未跑產品測試。隔離副本套用後，`mupdf-errors` 為 0 處。

## 附錄：各類條目（`docs/PITFALLS.md` 標題行號，基線 a040a3ad）

- **MuPDF 例外型別**：15, 1235, 2123
- **讀取或序列化改到活文件**：36, 826, 1262, 1271, 1587, 2109, 2116, 2130, 2144, 2210, 2218
- **安全、加密、殘留內容**：840, 847, 856, 865, 990, 997, 1020, 1029, 1047, 1065, 1096, 2043, 2051, 2059, 2067, 2075
- **外部 API 未宣告型別**：1531
- **Qt 物件生命週期、執行緒、重入**：51, 58, 354, 394, 554, 898, 906, 976, 1118, 1253, 2172, 2193
- **座標、旋轉、邊界框**：114, 344, 404, 474, 484, 747, 757, 767, 1402, 1538, 1545, 1559, 1706
- **字型與字符身分**：244, 264, 274, 1128, 1608, 1615, 1622, 1629, 1643, 1671, 1678, 1720, 1734, 1759, 1862, 1869
- **內容流語法與圖形狀態**：94, 1187, 1196, 1244, 1422, 1650, 1657, 1664, 1769, 1790, 1810, 1826, 1854, 1974, 2097, 2137
- **過期狀態、快取鍵、修訂號**：8, 44, 214, 224, 334, 434, 882, 962, 969, 983, 1038, 1056, 1168, 1573, 1580, 1840, 1911, 1918, 1932, 1939, 1960, 1967, 2151, 2158, 2165, 2179, 2186
- **提交、同意與結果語意**：666, 1074, 1086, 1372, 1440, 1448, 1456, 1463, 1471, 1479, 1487, 1883, 1890, 1897, 1904, 1925
- **證明與驗證的可信度**：1278, 1285, 1299, 1306, 1340, 1350, 1382, 1392, 1412, 1517, 1601, 1636, 1699, 1742, 1819, 1833, 1847, 1876
- **普查與量測工具失真**：1495, 1503, 1510, 1594, 1685, 1713, 1779, 1800, 1983, 1990, 1997, 2004
- **測試、工具鏈與開發流程**：22, 29, 65, 74, 84, 104, 464, 1004, 1011, 1178, 1205, 1330, 2011, 2090, 2200
- **介面版面、主題、控制項**：134, 144, 234, 364, 374, 414, 564, 707, 777, 784, 890, 913, 920, 927, 934, 941, 1148, 1158, 1946
- **編輯器與文字度量**：124, 154, 164, 174, 284, 294, 304, 314, 324, 579, 586, 596, 606, 616, 626, 636, 656, 676, 697, 717
- **分層與 API 契約**：254, 384, 424, 444, 646, 948, 955, 1320, 1953
- **PyMuPDF 與第三方行為事實**：534, 572, 1212, 1219, 1226, 1292, 1552
- **圖片、向量與物件操作**：204, 454, 494, 504, 514, 544, 737, 1108
- **列印與 Windows 平台**：184, 194, 524, 727, 791, 798, 805, 812, 819, 2019
- **效能與排程**：833, 873, 1138, 1313, 1432, 1524, 1566, 1692, 2027, 2035, 2083
