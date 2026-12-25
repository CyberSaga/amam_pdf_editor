# U5 v2 量測表

由 `python -m scripts.para_funnel report` 產生；判讀見 `plans/u5v2-report.md`。

- 案例：`{'head': '00026de5f1cf', 'product_diff': '4bd3d1220c38', 'tool': '7eb3982088a2', 'pymupdf': '1.27.1', 'census': 'a994d3766ebc', 'files_per_stratum': 8, 'files': 240}`
- 漏斗：`{'head': '00026de5f1cf', 'product_diff': '4bd3d1220c38', 'tool': '7eb3982088a2', 'pymupdf': '1.27.1', 'cases': '1aa622176536', 'controls': 11, 'poppler': True}`
- 分組：`{'head': '00026de5f1cf', 'product_diff': '4bd3d1220c38', 'tool': '7eb3982088a2', 'pymupdf': '1.27.1', 'census': 'a994d3766ebc'}`

## 一、分組

### 頁面去向

| 狀態 | 檔 |
|---|---|
| census:crash | 1 |
| census:no_pages | 16 |
| census:ok | 446 |
| census:open_error | 3 |
| census:password | 14 |
| census:timeout | 1 |
| ok | 1051 |

| 頁狀態 | 頁 |
|---|---|
| ok | 2424 |
| too_many_lines | 1 |


### 新舊分組差異（同頁同一組相鄰行）

| 角色 | 標籤 | 檔 | 頁 | 分段有變的頁 | 相鄰行對 | 新舊判斷不同 | 不給標籤時新舊不同 | A2 與 U5 原型一致 |
|---|---|---|---|---|---|---|---|---|
| holdout | 無 | 563 | 1227 | 527/1227 (43.0 %) | 45712 | 3615/45712 (7.9 %) | 3615/45712 (7.9 %) | 41727/45404 (91.9 %) |
| holdout | 有 | 0 | 0 | 0/0 | 0 | 0/0 | 0/0 | 0/0 |
| tuned | 無 | 321 | 807 | 354/807 (43.9 %) | 31451 | 2440/31451 (7.8 %) | 2440/31451 (7.8 %) | 27371/29419 (93.0 %) |
| tuned | 有 | 173 | 390 | 205/390 (52.6 %) | 14425 | 3663/14425 (25.4 %) | 1665/14425 (11.5 %) | 12587/14245 (88.4 %) |


### 對標籤的正確性（只有帶標籤的頁有真值）

| 角色 | 分組 | 地位 | 同段保留（行對） | 同段（檔平均） | 異段切開（行對） | 異段（檔平均） |
|---|---|---|---|---|---|---|
| holdout | off | 可計分 | 0/0 | 無 | 0/0 | 無 |
| holdout | on | 循環，不算證據 | 0/0 | 無 | 0/0 | 無 |
| holdout | blind | 可計分 | 0/0 | 無 | 0/0 | 無 |
| holdout | u5 | 循環，不算證據 | 0/0 | 無 | 0/0 | 無 |
| tuned | off | 可計分 | 4283/5013 (85.4 %) | 91.4 %（113 檔） | 2979/5920 (50.3 %) | 59.1 %（73 檔） |
| tuned | on | 循環，不算證據 | 4781/5013 (95.4 %) | 96.1 %（113 檔） | 5866/5920 (99.1 %) | 97.0 %（73 檔） |
| tuned | blind | 可計分 | 4417/5013 (88.1 %) | 90.3 %（113 檔） | 3986/5920 (67.3 %) | 70.4 %（73 檔） |
| tuned | u5 | 循環，不算證據 | 4436/5013 (88.5 %) | 93.9 %（113 檔） | 4862/5920 (82.1 %) | 89.7 %（73 檔） |
| tuned，A2 沒看過的頁 | off | 可計分 | 1437/1891 (76.0 %) | 83.4 %（20 檔） | 768/1914 (40.1 %) | 51.2 %（20 檔） |
| tuned，A2 沒看過的頁 | on | 循環，不算證據 | 1782/1891 (94.2 %) | 93.9 %（20 檔） | 1907/1914 (99.6 %) | 99.8 %（20 檔） |
| tuned，A2 沒看過的頁 | blind | 可計分 | 1623/1891 (85.8 %) | 86.6 %（20 檔） | 934/1914 (48.8 %) | 62.6 %（20 檔） |
| tuned，A2 沒看過的頁 | u5 | 循環，不算證據 | 1560/1891 (82.5 %) | 88.7 %（20 檔） | 1292/1914 (67.5 %) | 83.0 %（20 檔） |


帶標籤頁上沒有真值而未計分的行對：{'no_owner': 3389, 'mixed_owner': 103}


開旗標每頁多花（毫秒）：中位 3、p95 130、最大 7294

## 二、漏斗

### 走到哪一關

| 路徑 | 角色 | 案例 | opened | hit | text | target | preview | commit | undo | redo | save | reopen | second | done |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| on | holdout | 483 | 474 | 465 | 459 | 459 | 102 | 101 | 101 | 101 | 101 | 101 | 97 | 97 |
| on | tuned | 534 | 525 | 525 | 519 | 519 | 140 | 136 | 136 | 136 | 136 | 136 | 134 | 134 |
| ocr | holdout | 158 | 158 | 154 | 152 | 152 | 37 | 37 | 37 | 37 | 37 | 37 | 36 | 36 |
| ocr | tuned | 175 | 175 | 175 | 173 | 173 | 56 | 55 | 55 | 55 | 55 | 55 | 54 | 54 |
| off | holdout | 158 | 158 | 155 | 154 | 74 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| off | tuned | 175 | 175 | 175 | 173 | 82 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

### 結局

| 路徑 | 角色 | 案例 | done | failed | not_tried | other_tier | refused | unverified |
|---|---|---|---|---|---|---|---|---|
| on | holdout | 483 | 97 | 3 | 24 | 10 | 347 | 2 |
| on | tuned | 534 | 134 | 6 | 15 | 6 | 373 | 0 |
| ocr | holdout | 158 | 36 | 0 | 6 | 2 | 113 | 1 |
| ocr | tuned | 175 | 54 | 2 | 2 | 2 | 115 | 0 |
| off | holdout | 158 | 0 | 0 | 4 | 10 | 144 | 0 |
| off | tuned | 175 | 0 | 0 | 2 | 9 | 164 | 0 |
| locked | holdout | 14 | 0 | 0 | 0 | 0 | 14 | 0 |

### 產製器（旗標開、無 OCR）

| 產製器 | 留出檔 | 留出完成 | 調參檔 | 調參完成 | 最常見拒絕 |
|---|---|---|---|---|---|
| acrobat_resave | 8 | 0/25 (0.0 %) | 8 | 3/21 (14.3 %) | show_unbound 27、signed_or_widget_target 9、source_text_mismatch 3 |
| adobe_library_other | 1 | 1/6 (16.7 %) | 1 | 0/3 (0.0 %) | optional_content 3、object_in_text 2、reflow_does_not_fit 1 |
| autocad | 5 | 0/30 (0.0 %) | 1 | 0/6 (0.0 %) | unproven_clip 27、show_unbound 6 |
| cairo | 3 | 0/7 (0.0 %) | 1 | 0/6 (0.0 %) | object_in_text 5、source_text_mismatch 3、show_unbound 3 |
| chromium | 0 | 0/0 | 8 | 5/37 (13.5 %) | show_unbound 6、linked_owner 6、source_text_mismatch 6 |
| css_engine | 8 | 14/34 (41.2 %) | 0 | 0/0 | signed_or_widget_target 9、glyph_unavailable 4、alignment 3 |
| distiller | 6 | 9/25 (36.0 %) | 8 | 8/42 (19.0 %) | glyph_unavailable 15、object_in_text 7、alignment 6 |
| ghostscript | 8 | 10/42 (23.8 %) | 8 | 7/33 (21.2 %) | signed_or_widget_target 12、show_unbound 9、glyph_unavailable 7 |
| google_docs | 0 | 0/0 | 2 | 9/12 (75.0 %) | glyph_unavailable 3 |
| illustrator | 2 | 4/12 (33.3 %) | 8 | 2/25 (8.0 %) | show_unbound 12、optional_content 7、object_in_text 5 |
| indesign | 6 | 6/30 (20.0 %) | 8 | 20/39 (51.3 %) | show_unbound 15、signed_or_widget_target 12、glyph_unavailable 7 |
| library | 8 | 8/36 (22.2 %) | 8 | 8/34 (23.5 %) | show_unbound 21、signed_or_widget_target 12、glyph_unavailable 7 |
| libreoffice | 0 | 0/0 | 8 | 1/22 (4.5 %) | glyph_unavailable 10、signed_or_widget_target 6、object_in_text 4 |
| livecycle_forms | 3 | 3/18 (16.7 %) | 8 | 15/39 (38.5 %) | signed_or_widget_target 33、source_text_mismatch 6 |
| office_other | 2 | 2/6 (33.3 %) | 4 | 0/13 (0.0 %) | signed_or_widget_target 9、show_unbound 3、replacement_text 3 |
| other | 8 | 5/34 (14.7 %) | 8 | 9/39 (23.1 %) | show_unbound 24、signed_or_widget_target 12、object_in_text 8 |
| pdflib | 8 | 0/45 (0.0 %) | 1 | 0/6 (0.0 %) | show_unbound 45、source_text_mismatch 3、unproven_clip 3 |
| qt | 1 | 0/3 (0.0 %) | 1 | 0/6 (0.0 %) | unproven_clip 9 |
| quark | 8 | 15/42 (35.7 %) | 0 | 0/0 | glyph_unavailable 12、alignment 6、reflow_does_not_fit 5 |
| quartz | 8 | 2/34 (5.9 %) | 8 | 14/36 (38.9 %) | glyph_unavailable 13、alignment 9、show_unbound 9 |
| tex | 8 | 6/34 (17.6 %) | 8 | 4/30 (13.3 %) | glyph_unavailable 12、show_unbound 12、alignment 6 |
| unknown | 8 | 12/20 (60.0 %) | 8 | 8/24 (33.3 %) | show_unbound 9、glyph_unavailable 9、reflow_does_not_fit 1 |
| word_export | 0 | 0/0 | 8 | 10/31 (32.3 %) | glyph_unavailable 7、replacement_text 6、signed_or_widget_target 3 |
| word_pdfmaker | 0 | 0/0 | 8 | 11/30 (36.7 %) | signed_or_widget_target 9、glyph_unavailable 5、show_shared 2 |

### 編輯種類（旗標開、無 OCR）

| 段落 | 編輯 | 留出完成 | 調參完成 |
|---|---|---|---|
| 多行段 | 重打段內一詞 | 11/67 (16.4 %) | 21/73 (28.8 %) |
| 多行段 | 刪一詞 | 14/67 (20.9 %) | 24/73 (32.9 %) |
| 多行段 | 打段內沒有的字 | 2/67 (3.0 %) | 9/73 (12.3 %) |
| 單行 | 重打段內一詞 | 26/91 (28.6 %) | 33/102 (32.4 %) |
| 單行 | 刪一詞 | 34/91 (37.4 %) | 38/102 (37.3 %) |
| 單行 | 打段內沒有的字 | 10/91 (11.0 %) | 9/102 (8.8 %) |

### 拒絕原因（旗標開、無 OCR）

| 拒絕原因 | 留出案例 | 調參案例 | 檔 |
|---|---|---|---|
| show_unbound | 133 | 68 | 51 |
| signed_or_widget_target | 57 | 87 | 30 |
| glyph_unavailable | 43 | 81 | 88 |
| unproven_clip | 30 | 24 | 12 |
| object_in_text | 20 | 29 | 22 |
| alignment | 30 | 12 | 14 |
| source_text_mismatch | 15 | 18 | 10 |
| reflow_does_not_fit | 12 | 5 | 13 |
| malformed | 6 | 6 | 2 |
| optional_content | 0 | 10 | 3 |
| linked_owner | 0 | 9 | 2 |
| replacement_text | 0 | 9 | 2 |
| show_shared | 0 | 7 | 5 |
| source_ink_overlap | 0 | 4 | 3 |
| control_character | 0 | 2 | 2 |
| unbreakable_overflow | 0 | 2 | 2 |
| verification_failed | 1 | 0 | 1 |

### 失敗、錯誤、逾時逐筆

| 案例 | 檔 | 產製器 | 結局 | 沒過的檢查 |
|---|---|---|---|---|
| 47496c67bd211967:0:single:drop:on | issue2074.pdf | library | failed:commit | nothing_painted、文字原本就看不見（invisible） |
| f58c6d5cb2c2d49f:0:single:drop:on | issue4244.pdf | library | failed:commit | nothing_painted、文字原本就看不見（invisible） |
| c31a14e4b49ba8a5:159:multi:drop:on | artofwar.pdf | other | failed:second_quarter_pixel | Poppler 段外 79 像素，最大色階差 64 |
| c31a14e4b49ba8a5:159:multi:novel:on | artofwar.pdf | other | failed:second_quarter_pixel | Poppler 段外 79 像素，最大色階差 64 |
| c2dd3e2128fff1e8:1:single:repeat:on | issue12714.pdf | quartz | unverified:second_blind | TIER2R_PARAGRAPH_RESET |
| c2dd3e2128fff1e8:1:single:drop:on | issue12714.pdf | quartz | unverified:second_blind | TIER2R_PARAGRAPH_RESET |
| c2dd3e2128fff1e8:1:single:repeat:ocr | issue12714.pdf | quartz | unverified:second_blind | TIER2R_PARAGRAPH_RESET |
| 13e633e7ad270050:0:single:repeat:on | issue8330.pdf | quartz | failed:commit | nothing_painted、文字原本就看不見（covered） |
| 13e633e7ad270050:0:single:drop:on | issue8330.pdf | quartz | failed:commit | nothing_painted、文字原本就看不見（covered） |
| 13e633e7ad270050:0:single:repeat:ocr | issue8330.pdf | quartz | failed:commit | nothing_painted、文字原本就看不見（covered） |
| 1c673d35678a8fde:2:multi:repeat:on | tracemonkey_with_editable_annotations.pdf | tex | failed:second_quarter_pixel | Poppler 段外 292 像素，最大色階差 64 |
| 1c673d35678a8fde:2:multi:drop:on | tracemonkey_with_editable_annotations.pdf | tex | failed:second_quarter_pixel | Poppler 段外 292 像素，最大色階差 64 |
| 1c673d35678a8fde:2:multi:repeat:ocr | tracemonkey_with_editable_annotations.pdf | tex | failed:second_quarter_pixel | Poppler 段外 292 像素，最大色階差 64 |
| e1c4920a310de4c8:0:multi:drop:on | test-horizontal-texts.pdf | word_export | failed:commit | still_glyph_pixels_changed、6 倍下 3 字，最大色階差 3 |

### OCR 共存

| 同案例無 OCR | 同案例有 OCR | 案例 |
|---|---|---|
| done | done | 90 |
| done | not_tried | 1 |
| failed | failed | 2 |
| not_tried | not_tried | 7 |
| other_tier | other_tier | 4 |
| refused | refused | 228 |
| unverified | unverified | 1 |

| 時點 | 搜得到的 OCR 字 | 案例 |
|---|---|---|
| planted | 壓在段落上 1、別處 1 | 329 |
| committed | 壓在段落上 1、別處 1 | 93 |
| undone | 壓在段落上 1、別處 1 | 92 |
| redone | 壓在段落上 1、別處 1 | 92 |
| reopened | 壓在段落上 1、別處 1 | 92 |

### 同一點，旗標關與開

| 旗標關 | 旗標開 | 同點同規則案例 |
|---|---|---|
| not_tried | not_tried | 5 |
| not_tried | refused | 1 |
| other_tier | done | 15 |
| other_tier | other_tier | 3 |
| other_tier | refused | 1 |
| refused | done | 76 |
| refused | failed | 2 |
| refused | not_tried | 2 |
| refused | other_tier | 1 |
| refused | refused | 226 |
| refused | unverified | 1 |

### 其他觀察

| 觀察 | 數字 |
|---|---|
| 提交後重新點同一處，段落文字等於新文字 | 321/335 (95.8 %) |
| 有字形可作 6 倍放大比對的提交 | 334/335 (99.7 %) |
| 第二渲染器（Poppler）的判斷 | same 321、quarter_pixel 5、blind 3 |
| 其中段外差異不編輯只另存就有 | 1 |
| 原檔重渲染對照有雜訊 | 0/335 (0.0 %) |
| 補進同字型字形的提交 | 0/335 (0.0 %) |
| 拒絕後文件未變 | 1270/1270 (100.0 %) |
| 放不下，但可推開下方段落（未提交這條路） | 2 |
| 語料原檔雜湊不變 | 1679/1679 (100.0 %) |
