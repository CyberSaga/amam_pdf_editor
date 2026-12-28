# A2 decisions (Tier 2R, revision 18 of paragraph-grouping-reflow.md)

I/P decisions taken by the implementer. U/R/S questions go through `scripts/owner_ask.py`.
Evidence levels: measured / test / read-only / judgement.

| # | Decision | Why | Evidence |
|---|---|---|---|
| 1 | Rewrite unit is a chunk (run of text/paint operators inside one BT..ET) and a segment (consecutive shows of the paragraph), not a whole text object | Word puts colour, `2 Tr` and `Tc` inside BT; LaTeX writes a page in one BT | measured on corpus streams |
| 2 | Emit in user space through any upright diagonal Tm x CTM; state carried verbatim per run | Skia flips and scales the CTM | measured |
| 3 | Own interpreter in `page_pass.py`; `replay.py` and the lexer stay untouched | A3 owns Tier 1 / TJ / marked content, A5 owns inline images | hand-off |
| 4 | Glyph codes are learned from the page trace, then proven through ToUnicode/encoding | fonts without a usable program route | judgement |
| 5 | Justification classes: `cjk`, `space`, `gap` (kern-made word space) | LaTeX paints no space glyph | measured |
| 6 | A typed space in a font with no space glyph becomes a gap of the median word gap | same | judgement |
| 7 | One-line and ragged paragraphs may use neighbour line ends as measure | otherwise one line has no measure | judgement |
| 8 | Superscripts keep a per-glyph offset from the line baseline | one baseline per line is wrong for them | judgement |
| 9 | Donor subset is cut by our own retain-GID subsetter | `model/` may not import fontTools (test_layer_boundaries) | read-only |
| 10 | Ink boxes come from the renderer's glyph bound, checked against rendered ink | declared boxes differ from ink | not yet measured |
| 11 | After apply: rebuild the page pass, compare plan and result, raster diff outside the band | "engine success" is not proof | design |
| 12 | v1 refuses: rotated page, RTL, Type3, non Identity-H Type0, pattern fill, `gs` with Font/SMask, unproven clip, hard-break edits, restyle, centred/right alignment | fail closed | design |
| 13 | MuPDF rounds declared widths to 1/1000 em; glyphs are joined to the trace at the drawn position, tolerance 0.01 pt | 0.05 pt drift after 54 glyphs in LaTeX | measured |
| 14 | A first-line indent opens a paragraph when the line above is short or ends a sentence | LaTeX/book typography has no list marker | test pending |
| 15 | A line that stops at least 3 em short of a known column edge is a hard break; doubt means soft | grouping must not fuse table cells into prose | test pending |

## Files

- Direct (A2 only): `model/paragraph_grouping.py`, `model/paragraph_evidence.py`, `model/text_reflow.py`,
  `model/text_commit/page_pass.py`, `model/text_commit/struct_owners.py`, `test_scripts/a2_*`, `test_scripts/test_a2_*`.
- Shared wiring, delivered also as a separate diff: `text_block*.py`, `dto.py`, `engine.py`, `pdf_text_edit.py`, controller, view.

## Blocked

- Section 7 acceptance and default-on (S7): the reference file is not on this machine. The flag stays off.

## After the U5 draft (S2/S3 are prototypes until re-checked against the READY census)

| # | Decision | Why | Evidence |
|---|---|---|---|
| 16 | A known equal structure owner overrides line fullness and indent; a known different one always splits | 93.0 % / 99.6 % agreement with tags on 213 files | measured, on the files used for tuning |
| 17 | Two one-line blocks join up to 1.9 type sizes by geometry, 2.5 with one owner | one line has no pitch | measured, same files |
| 18 | A dot-leader line ends its paragraph | contents pages were fused | measured; test pending |

## After the READY census

| # | Decision | Why | Evidence |
|---|---|---|---|
| 19 | Rewrite unit is one show operator (replaces 1): every glyph stays in the operator that painted it, an inserted glyph joins its neighbour's | marks, clip, colour and stream order cannot change | design; S5 tests |
| 20 | A ragged line whose next unit had room is the author's break and is not crossed | addresses and lists were pulled together | probe 7 |
| 21 | Hangul is refused | Q6: no space is painted at its line breaks | read-only (census, one file) |
| 22 | `office-report-23p.pdf` is corpus data only, never the section 2 reference file | different document (Word export, 23 pages) | verified by sha256 |

## 接線之後（2026-12-24）

23. **一次編輯只改一條內容串流。** 既有的復原只保證「恰好一條」；跨兩條的段落回 `several_streams`，交給下一層。
24. **段落四周的東西分兩種。** 包住整段的外框是「容器」，結果不得超出；其他文字與線條是「障礙」，結果碰到它的深度不得超過原稿本來的深度。
25. **作者自己換行的地方不增不減。** 兩個換行之間各自重排；行首新打的字屬於上一行的詞時，跟著該詞走。
26. **提交時重新規劃，不用快取。** 在副本上重算並要求代號相同；不同就是預覽過期。
27. **旗標** `TEXT_COMMIT_PARAGRAPH=1`，預設關。關閉時索引與改動前逐頁相同。
28. **沒有畫出任何改變的編輯要拒絕**（`edit_paints_nothing`），不得回報已提交。
29. **預覽圖對齊編輯框左上角**；結果多一行時編輯框跟著長高。
30. **新字用哪個字型**：鄰字的字型若在本段寫過同類文字就用它；否則用最近的同類文字的字型。找不到字形時只找「同一字型」的其他來源，不換字型。
31. **「推開下方段落」是按鈕，不是對話框**（計畫 C.4 原為對話框）。只在放不下、而且搬動後的結果已驗證時才出現；自動套用與點旁邊都不會搬動別人。
32. **行距以墨跡判定放不放得下**，不是以行框；同一版面能放的就放。頁上有本程式自己的文字框時不提供（它另有位置紀錄）。
33. **行距倍數的 1 倍** = 本段字型 `hhea` 的上伸 − 下伸 + 行間距，取段內最高者；讀不到用 1.2 em。
34. **編碼看不懂但頁面已寫過的字可以再用。** 同一字型、同一代碼在本頁已畫出該字，且 `/Widths` 有寬度；仍要求代碼對應唯一字形。
35. **只屬於編號的替代文字不擋編輯。** 編號不會被改（`label_edit` 拒絕），所以 Google 文件在編號後的零寬空格標記保留即可。
36. **系統字型補字**：名稱只用來挑候選；證明照計畫 D 節：子集裡每個有內容的字形，在安裝的字型裡都要有而且位元組與寬度相同（缺一個就不成立）；微調程式（`cvt`、`fpgm`、`prep`）與 `maxp` 的微調上限相同；要補的字所屬文字類別至少 20 個共同字形。安裝的字型可以比較新、字形較多。對齊用的尾端零位元組（最多 3 個）不算差異。同頁其他子集也用同一條 20 字形的規則。
37. **補字的子集自己產生**（標準函式庫），不經 fontTools：同輸入必同輸出，也不違反 `model/` 的相依限制。
38. **補字的復原**沿用既有單串流復原，外加「先放回串流、再取下字型」；重做反之。以內容辨認字型，不信物件編號。
39. **未做 S6a（同文件其他頁的字型當來源）。** 探針顯示只多涵蓋約 2 %；系統字型涵蓋較多。
40. **一條路徑畫出整個表格時，逐段看線。** 外框包住段落並不代表裡面的橫線不存在；填色的矩形仍視為整塊。往下長的行，從原段落底部到新位置之間碰到任何線條都算放不下，即使新位置剛好落在線的另一邊而沒壓到。段落自己的行與行之間有線時不編輯（`object_in_text`）。
41. **區塊管理員的分段開關**在取用時設定，模型沒有設定值（測試的空殼模型）時視為關閉。
42. **頁上有便利貼或附件圖示時，寫入後先畫一小角。** 沒有外觀的註解在寫入後，MuPDF 會先回報原始 `/Rect`，畫過才回報圖示的框；頁面指紋含這個框。原本會造成「提交成功但復原被拒」與預覽全部過期。現行引擎每次提交都會畫實際頁面，所以本軌自己的寫入也比照（`donor_fonts.settle`）。共用的指紋函式未改。
43. **兩行之間的線以兩行合起來的寬度判斷**，不是只看兩行都有字的部分：短末行右側、下一段上方的線，收緊行距時會被跳過去。
44. **補字寫頁面一律用 `xref_set_key_exact`／`xref_object_exact`。** PyMuPDF 自己的方法會重印整個物件，把 `/Odd#5Cu0041` 這類名稱改成別的名稱。
45. **未內嵌字型的單詞編輯，可以再用同一個 show 已畫出的字（2026-12-26 夜班 A 線，內部機制決定）。** 與第 34 條同一道理，但範圍更窄，用在 Tier 0／1 的規劃：字型未內嵌、名稱沒有子集標籤、descriptor 明示 Nonsymbolic 且非 Symbolic、沒有字型程式也沒有可用 face、字族不在既有白名單內時，取代字元只要都是來源 show 已畫出的可列印 ASCII 代碼，就算有字形證據（只能刪字或重排）。沒畫過的字元、沒有 descriptor 或 `/Flags`、Symbolic、帶子集標籤、沒有 `/Widths` 的字型照舊拒絕；白名單與綁定容差未改。第一版沒有 descriptor 條件，會讓 `test_text_commit_widths_hardening.py` 的既有反例（不認得的未內嵌字族 `AB→BA`）變成接受，所以收窄，那些測試原封不動通過。可回退：`model/text_commit/fonts.py` 的 `painted_codes_attested`／`painted` 參數、`plan.py` 簡單字型分支的兩個呼叫、`test_text_commit_painted_glyph_proof.py`，並把 `known_gaps.py` 的 `text_matrix.word.issue18208` 加回去。
46. **Tier 2R 三處改成「不知道就拒絕」（2026-12-26 夜班 E 線，內部機制決定）。** (a) 結構樹讀不到不等於沒有 owner：頁面連到結構樹、而答案需要的部分讀不出來（物件載不進或超過解析上限、型別不對、往上超過 64 層）時，`owner_chains` 丟 `StructureUnreadable`；Tier 2R 以 `structure_unreadable` 拒絕，分段證據退回只看幾何（那裡不寫入）。文件沒有樹、頁面沒有 `/StructParents`、ParentTree 沒有這一頁、陣列裡的 null、沒有 `/P` 的孤兒元素、循環，仍是正常答案：veraPDF 的 PDF/UA 合格檔就有孤兒元素，第一版把它當成讀不到會多拒絕 7 頁，所以收窄；循環的既有測試不動。(b) 標記內容的屬性清單逐 token 讀，不用正規式：`MarkedContent` 多了 `keys`／`mcid`／`resource`，`BDC /Tag /Name` 透過頁面自己的 `/Properties` 解析。讀不出來（不是鍵值對、鍵重複、`/MCID` 不是單一非負整數、名稱查不到、表是繼承來的、`/MCID` 是間接參照）就是 `keys=None`，Tier 2R 以 `marked_content_unreadable` 拒絕。原本的位元組子字串檢查保留，原本會拒絕的不會變成接受。(c) `apply_patchset` 寫到一半丟例外時，先把已寫的串流放回去再讓例外出去（Tier 0／1／2R 共用，成功路徑不變）；`tier2r._commit` 的 `take_back` 也放回串流，所有失敗出口都經過它。(d) 來源障礙物量過後不加快取：每次規劃各建一次，0.04–0.6 ms，不到規劃時間的一成；快取要另訂頁面狀態失效規則，不划算。可回退：`struct_owners.py`、`page_pass.py`、`paragraph_source.py`、`paragraph_evidence.py`、`tier2r.py`、`patch.py` 的對應段落，以及 `test_a2_fail_closed.py`。
47. **「放不下」先問單行引擎，問不到才定案（2026-12-28，修改原本「放不下就定案」的規則）。** 段落重排放不下時，Tier 0／1 可以接手，因為它們自己會證明新文字右邊是空的、沒有超出頁面，結果與旗標關閉時相同。它們也拒絕時，理由維持 `reflow_does_not_fit`，不提供重建，「推開下方段落」照舊提供。單行能改時不提供「推開下方段落」。預覽與提交順序相同。
48. **畫面完全沒變就拒絕，看的是畫出來的結果（2026-12-28，補第 28 條）。** 第 28 條原本只看得出「沒有任何運算子要改」；隱形文字（`3 Tr`）與被圖片蓋住的文字會改到內容、畫面卻不變。現在試算後整頁畫面與之前相同就回 `edit_paints_nothing`，而且定案：單行引擎與重建都不得接手。第 28 條原本的情況（標籤後的空隙）維持交給下一層。單行引擎自己遇到隱形文字的行為未改。
49. **段落預覽壞掉不影響單行預覽（2026-12-28）。** 兩個目標分開推導；背景預覽中段落層丟例外時，重開一份乾淨的副本再跑單行，該次編輯不再問段落層。提交時的例外照舊往外丟，不接手。沒有單行目標時顯示「預覽產生失敗」。
50. **Linux 上照跑改用假子程序的探測測試，不略過（2026-12-28）。** 受限子程序只支援 Windows（D5 不變），但大部分測試用假的子程序檢查我們自己的邏輯，用 `contained_probe_assumed` 在每個平台執行；真的要啟動子程序的才標 `needs_contained_child`，非 Windows 略過。

審查（2026-12-28，plan-code-reviewer）對第 47 條的疑慮：單行引擎不看裁切範圍，可能把被裁掉的字當成功。實測不成立：被裁掉的字讀不回來，單行引擎會拒絕（`test_a_line_a_clip_would_cut_off_is_refused`）。
