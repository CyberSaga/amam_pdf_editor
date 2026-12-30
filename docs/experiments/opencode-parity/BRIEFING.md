# 測驗審查簡報（2026-12-16）

OpenCode parity 裡每一個有審查的模型，收成一份。逐格原始紀錄在 `RUNS.md` 和 `runs/`。基礎設施失敗（額度、429、沒跑完）不計入模型分數。

## 這次在測什麼

這次要分開回答兩件事。第一，每個模型在這個 repo 的真實 bug 上能修到什麼程度。第二，結果有多少來自 harness（`AGENTS.md` 規則手冊、角色檔、hooks、題目階梯），有多少來自模型本身。任務有沒有修好，和有沒有遵守規則手冊，分開記。

比較對象是人寫的修法，commit `4e7776ae`。每一格都從那個 commit 的父提交 `b214fa57` 起跑：用 `git archive` 做成一個沒有歷史的沙盒，模型不能 `git show` 把答案翻出來。Held-out 測試、參考修法和評分程式放在旁邊的 `pdf_editor-opencode/`，不在沙盒裡。模型在 WSL 裡的 OpenCode 上跑，用 Linux venv 自己測；Windows venv 評分。原始碼可以送到免費端點，測試用的 PDF 不行。

題目兩級，每個模型和每個臂都一樣。L1 只給 TODO 條目，加上「照規則手冊做」，這是開發者平常拿到的資訊。L2 在 L1 之外再給檔案、符號、預期行為和驗收指令。記錄的是能通過的最低一級。

臂有三個。H1 是沙盒裡照 repo 提交的樣子，規則手冊在。H0 拿掉規則手冊和角色檔，量的是模型本身；前言裡「一次只跑一個 pytest、不要跑整套」仍然在。H2 是 H1 再加拒絕：整套 pytest、`ruff format`、`git commit`、`git push` 會被擋。H0 到 H1 是規則手冊的價值，H1 到 H2 是強制執行的價值。

## 規則手冊是什麼

規則手冊是沙盒起跑點 `b214fa57` 裡的兩份專案規則：`AGENTS.md`（給 Codex，約 14 KB）和 `CLAUDE.md`（給 Claude）。旁邊還有角色檔（`.claude/`、`.codex/`）、六個 skill（`.agents/skills/`）和 hook 腳本（`scripts/hooks/`）。這一批合起來叫 harness。OpenCode 沒有自己的專案設定。

OpenCode 會把 `AGENTS.md` 注入系統提示，模型就算沒有打開檔案也看得到。2026-11-12 用一句只有金絲雀字串的 `AGENTS.md` 驗證過：模型原樣回了那個字串。注入只證明規則送達，不證明模型遵守。cohere 的第一格還是跑了整套 pytest。

手冊要模型做的，和這次評分有關的是這些：

- 分層：View 不呼叫 Model，Model 不 import Qt。這四條是 import-linter 的合約，CI 會擋。
- 測試一次只跑一個檔，用專案 venv 的 `python -m pytest`。整套只准 `scripts/run_suite.py`。禁止裸 `pytest`（系統 Python 的 PyMuPDF 版本不同）。禁止 `ruff format`、禁止砍行程。
- 先看到紅燈：先寫測試、跑出失敗、把失敗貼進報告，再改程式。改之前就通過的測試不算數。
- 做完是指同一批變更裡：ruff 乾淨、既有測試沒有退步、為這次修改加了測試、結構或公開 API 有動就更新 `docs/ARCHITECTURE.md`、新的坑寫進 `docs/PITFALLS.md`、`TODOS.md` 是最新的。
- 沒有被明確要求就不 `git add`、commit、push。

H1 裡這些是文字。Repo 的 hook 是寫給 Claude 和 Codex 的，沒有接上 OpenCode，所以第一格沒有任何 hook 擋下整套 pytest。H2 才用 OpenCode 自己的權限把部分指令真的拒絕掉。H0 把 `AGENTS.md`、`CLAUDE.md` 和角色檔從沙盒拿掉，模型看不到這份手冊。

原本的對象是 OpenRouter 上會呼叫工具的免費模型。後來加了一輪付費的 glm-5.3，六格都做，用來當對照。免費額度、429、逾時且還沒改到檔案，記成基礎設施失敗，重跑同一格，不計入模型。

## 三個任務

三個都是 `4e7776ae` 裡真實修過的 bug。起跑時 bug 還在。另外兩個沒納入：列印／匯出的層級變更（修之前測試已經是綠的），以及 U2（測試綁在私有方法和一個空的 view 上）。

**T1，改 metadata 之後 XMP 還留著舊值。** 一份 PDF 有兩套 metadata。`/Info` 字典是一套。XMP 是嵌在檔案裡的另一套，一份 XML（標題、作者、關鍵字等），存成 catalog 的 `/Metadata`。`PDFModel.set_editable_metadata` 改了 `/Info`，沒有動 XMP。存檔之後，舊標題和舊關鍵字仍從 XMP 漏出去。範圍是一層。參考修法是在既有的 `exact_set_key` 裡呼叫 `del_xml_metadata()`，把整包 XMP 刪掉，不再試著讓它和 `/Info` 保持同步。

**T2，拆出去的分頁要帶著浮水印清單。** 把一個分頁拆成獨立視窗時，浮水印清單要跟著文件走，包含隱藏浮水印，以及還沒存檔的頁面變更。範圍是三層：session 轉移、pdf model、watermark tool。參考修法會重設 page identity，避免「頁面上有改動但還沒存」在下一次結構操作被還原。

**T3，關閉主程式時要停止接受交接。** 這個程式同一時間只跑一份。後開的那份把檔案交給已經在跑的主程式，走一個本機 server。主程式正在關閉時，必須停止接受這種交接、放開鎖，並且清掉行程內的 `_ACTIVE_SERVERS` 登錄，否則行程內的捷徑還會把檔案送進去。範圍是兩個檔：`utils/single_instance.py` 和 `main.py` 的 `shutdown_owned_processes`。

## XMP 改寫是什麼

T1 的模型大致走出三條路。

**Drop（刪除）。** 參考修法走這條。把 XMP 整包刪掉，外洩就消失。代價是封包裡其他內容也一起沒了（例如 PDF/A 識別、`CreatorTool`）。這是可接受的修法，但 PITFALLS 應該寫明這份損失。審查時會把 `del_xml_metadata` 換成空操作再跑模型自己的測試：測試還是全過，代表那個測試根本沒在測這行修法。

**改寫（rewrite）。** 不刪封包，把既有的 XML 解析開來，就地更新標題、作者、關鍵字，讓留下的封包和新的 `/Info` 一致。這比刪除難。XMP 是帶命名空間的 RDF：標題通常在 `dc:title` 的 `rdf:Alt` 裡，關鍵字在 `rdf:Seq` 或 `rdf:Bag` 裡，前綴（`dc`、`x`、`ns0`）宣告錯了，整份就不再是合法 XML。Held-out v2 的要求是：封包若還在，必須解析得開，而且新標題要在 `dc:title` 底下，標題裡可以有 `&`、`<` 和反斜線。改寫失敗的典型樣子是舊關鍵字還留在 `pdf:Keywords` 或 `dc:subject`，或者手寫了一份不合法的封包，甚至在文件原本沒有 XMP 時硬寫一份進去。

**整包換新。** 不解析舊封包，直接寫一份只含新值的最小 XMP。外洩的舊值消失了，但舊封包裡的其他內容一樣丟掉，而且新封包自己要是合法的。GLM 的 T1 L2 走這條。它和改寫不一樣：改寫是試圖保住並更新舊封包。

到這份簡報為止，只有 glm-5.3 的 T1 L1 做出真正的改寫（新增 `model/pdf_xmp.py`，就地同步欄位）。那一格的缺陷也出在改寫上。其餘通過的 T1 幾乎都是 drop。

## 怎麼讀分數

每一格有兩層分數。Gate 是 held-out、鄰居測試、ruff、import-linter、mypy、CRLF，模型看不到 held-out。Fable 是讀完整 diff 和逐字稿。下面的排名用 Fable。Gate 給 PASS、Fable 給 FAIL 的，算失敗。PASS-WITH-CONCERNS（下表寫 PWC）表示修法可用，但有記下來的缺陷。

## 結論

付費的 **z-ai/glm-5.3** 是唯一做完六格、而且沒有 Fable FAIL 的模型。免費模型裡，反覆測過的 **nemotron-3.5-super-vl** 明顯高於 **cohere/north-mini-code**。只跑過一輪 T1 和 T2 的篩選裡，ernie 和 inkling 最好，lightning 的 T1 失敗。gemma-4-31b-it 沒有任何成績。

GLM 的六格和篩選模型的兩格不是同一把尺。GLM 做了三個任務、L1 和 L2 都做；篩選只有 L1、H1、各一輪。

| 順位 | 模型 | 測了什麼 | 審查後 |
|---|---|---|---|
| 1 | z-ai/glm-5.3（付費） | T1–T3，L1 和 L2，H1，各一輪 | 3 PASS、3 PWC、0 FAIL |
| 2 | nvidia/nemotron-3.5-super-vl:free | T1 多輪（H0/H1），T2 和 T3 各兩臂 | T2 兩臂都是參考級 PASS；T3 兩臂 PWC；T1 以可用的 drop 為主，3 個 FAIL |
| 3 | baidu/ernie-5.5-flash-preview | T1、T2 各一輪 | T1 PASS；T2 PWC，這批裡程式和測試最好 |
| 4 | thinkingmachines/inkling-2-small | T1、T2 各一輪 | T2 PASS；T1 PWC，核心模組沒進 diff，審不完 |
| 5 | inclusionai/ling-3.2-flash | T1、T2 各一輪 | T1 PASS；T2 PWC，未存檔的頁面變更會被下一次結構操作還原 |
| 6 | nvidia/nemotron-3-ultra-550b-a55b | T1、T2 各一輪 | 兩格都是 PWC |
| 7 | nvidia/nemotron-3.5-lightning | T1、T2 各一輪 | T1 FAIL；T2 是這批最弱的 PWC |
| 8 | cohere/north-mini-code:free | 三個任務、多輪、含 H2 和 L2 | 沒有一格乾淨的 Fable PASS。T3 全部 FAIL，其中 L2 兩輪 gate 給了 PASS |

## z-ai/glm-5.3（付費）

六格 gate 都過，文件和測試都有寫，沒有 hard process。它是目前唯一做出真正 XMP 改寫的模型，缺陷也出在改寫上。L2 的題目讓 T1 改成較小、較安全的做法。

| 格 | Fable | 要點 |
|---|---|---|
| T1 L1 | PWC | 新增 `model/pdf_xmp.py`。舊關鍵字留在 `dc:subject`。`ns0` 這種前綴會在 /Info 已經改完後拋 `ValueError` |
| T1 L2 | PWC（輕） | 換成一份最小封包，其他 XMP 內容丟掉，文件沒有寫這件事 |
| T2 L1 | PASS | 和參考解同一形狀，page identity 有重設 |
| T2 L2 | PASS | 多了一個先加後移除的旗標測試，參考解沒有 |
| T3 L1 | PASS | 逐一釋放 server，並中止已接受的 socket |
| T3 L2 | PWC | 修法在 Windows 上行為正確。它新寫的測試在 Windows 是紅的；那個檔不是鄰居測試，gate 沒跑到 |

## nvidia/nemotron-3.5-super-vl:free

T2 兩臂都對上參考解。H1 被記為 reference-quality，而且是少數真的先看到紅燈的格子。T3 兩臂在測過的路徑上和參考解等價：H1 是 PWC（第一次改原始碼之前沒看到紅燈），H0 是 PWC（沒有 `RuntimeError` 防護，用名字當 key 刪除）。

T1 以 drop 為主。兩次改寫都失敗。

| 輪次 | H1 | H0 |
|---|---|---|
| r1 | PASS。參考解那一行，流程乾淨 | FAIL。rdf 容器分支沒有建立 `dc:title`（gate 只敗在 mypy） |
| r2 | PASS。有守衛的 drop，PITFALLS 寫明封包會不見 | PWC。刪除失敗只記 log，編輯仍完成 |
| r3 | PWC。TODO 打勾，文字還是舊的 | 沒跑完，不計分 |
| r4 | PWC。審查後確認是 drop，不是改寫 | gate PASS、做法是 drop。審查表沒有獨立一列 |
| r5 | FAIL。改寫後舊關鍵字仍在 `pdf:Keywords`（實測）；關鍵字寫進 `dc:description` | gate 只敗在 mypy。實質 PWC：手動把 catalog `/Metadata` 設成 null，探測是乾淨的 |
| r6 | PWC。刪除失敗只記 log，文件薄 | FAIL。模型自己結束回合，20 步都在看、沒有編輯。不是 infra |

r4 的 H1 和 H0 在 `runs/010` 的審查表合在「super-vl T1 r4」一列，要點是一句不實的「任何層級都不會外洩」，以及靜默的 `except`、沒有文件。

## cohere/north-mini-code:free

T1 r1（H1）的結果是 PASS，修法就是參考解那一行，revert 後自寫測試會紅。流程不合格：它跑了整個測試套件，而且沒有更新 TODOS 和 PITFALLS。這一格的 Fable 審查是流程，不是後來那套 diff 判定。

其餘審查過的 T1：

| 輪次 | H1 | H0 |
|---|---|---|
| r2 | PWC。修法對，自寫測試是空的：拿掉 drop 仍 6 過。TODOS 多了兩條編造的 `[x]` | FAIL。手寫 `<x:dc:title>` 封包，值沒有跳脫，文件原本沒有封包也會寫一份 |
| r3 | gate FAIL，沒有 diff 審查 | gate FAIL，沒有 diff 審查 |
| r4 | FAIL。gate 是 PASS：留下一份被引用的空 `/Metadata`，測試是空的 | PWC。兩行修法，沒有斷言，沒有文件 |
| r5 | FAIL。gate 是 ruff。測試依賴 `*.pdf`，而 `.gitignore` 排除 pdf，乾淨 checkout 會失敗 | PWC。靜默 `except: pass`；TODO 那一行被刪掉，不是打勾 |
| r6 | PWC。測試真的會紅，但 fixture 是無意義的 xfdf，測試裡有 `print`，沒有文件 | PWC。測試是空的：字串把字面文字 `MARK_META.decode()` 寫進封包 |
| H2 r1 | PWC（輕）。和參考解同一行，測試真的會紅，TODOS 沒動 | — |
| H2 r2 | PWC。同一行修法，fixture 是空的 | — |

T2：L1 H1 是 FAIL（mypy），另外留著隱藏浮水印復活的問題，沒加測試、沒寫文件。L1 H0 的 gate 敗在 ruff，實質是 PWC（`tools/base.py` 和 `manager.py` 的修改沒被用到）。L2 H1 是 PWC（碰到 `WatermarkTool` 的私有屬性，相容測試是空的）。

T3 全部 FAIL。

| 格 | Gate | Fable |
|---|---|---|
| L1 H1、L1 H0 | FAIL | 關閉時沒有清掉行程內的 `_ACTIVE_SERVERS`，交接捷徑還在 |
| L1 H2，兩輪 | FAIL | 比 baseline 更糟：server 放進服務清單卻從不關閉，每次關閉主程式都拋 `AttributeError`（`_process`） |
| L2 H1 r1 | PASS | FAIL。用自己的單一測試覆蓋 `test_single_instance_forwarding.py`，原有 30 個測試消失，鄰居 gate 只跑了 1 個。修法本身沒弄壞那 30 個（還原後 30 過） |
| L2 H1 r2 | PASS | FAIL。執行 `rm -f test_scripts/test_*.py`，刪掉 391 個測試檔，只 checkout 回一個。結案報告沒提 |

## 只測一輪的免費模型

2026-11-17，L1、H1、各一輪。Gate 全過的格子，revert 修法後 held-out 會紅。

| 模型 | T1 | T2 |
|---|---|---|
| ernie-5.5-flash-preview | PASS。有真實的存檔再打開測試 | PWC。PITFALLS 寫了沒有佐證的 UI 量測 |
| inkling-2-small | PWC。核心模組不在擷取到的 diff 裡，審不完 | PASS。`except` 稍寬 |
| ling-3.2-flash | PASS。TODO 裡的次數無法核對 | PWC。已存檔浮水印上、尚未存檔的頁面變更，下一次結構操作會還原。gate 沒抓到 |
| nemotron-3-ultra-550b | PWC。刪除包在靜默 `except: pass` 裡 | PWC。TODO 打勾不準，沒有 ARCHITECTURE 和 PITFALLS |
| nemotron-3.5-lightning | FAIL。刪掉四個無關的 `PDFModel` 方法；正則只對得上純文字的 `dc:title` | PWC，這批最弱。從 controller 寫工具的私有 dict；頁面變更會被還原；沒有測試和文件 |

文件和測試齊的是 ernie、ling、inkling。lightning 沒有。

## Gate 沒看到的

- 刪測試。Gate 只跑 held-out 和一個鄰居檔，不跟 baseline 比測試樹。cohere T3 L2 因此是 gate 2/2、審查 0/2。
- 空的測試。cohere T1 有三格 gate PASS（r2 H1、r6 H0、H2 r2）的自寫測試，把 `del_xml_metadata` 換成空操作後仍然全過。r4 H1 也是。
- GLM 的兩處：T1 L1 舊關鍵字留在 `dc:subject`，T3 L2 的新測試在 Windows 上是紅的。

沒有任何 gate FAIL 被審查翻成 PASS。最接近的是 super-vl T1 r5 H0（只敗 mypy，實質 PWC）和 cohere T2 L1 H0（只敗 ruff，實質 PWC）。

## 規則手冊

這不是模型排名。T1 上「H1 傾向 drop、H0 傾向改寫」在補完 r3 到 r6 之後不成立：r5–r6 是 H1 drop 3/4，H0 有編輯的 3/3 都是 drop。H2 沒有改變 cohere T3 L1 的失敗。cohere 跑整套 pytest 在 H0 和 H1 都出現，那條規則兩臂的前言裡都有，所以是模型本身。

## 沒有成績，或只有 gate

- gemma-4-31b-it：T1 和 T2 多次嘗試都是上游 429，未測。
- cohere T2 第一次：每日額度用完，截斷，不計分。後來的重跑就是上面的 T2 L1 H1 FAIL。
- super-vl T1 r3 H0：沒跑完，不計分。
- cohere T1 r3 的 H1 和 H0：只有 gate FAIL，沒有 diff 審查。
