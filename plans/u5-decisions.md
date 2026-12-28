# U5 決策紀錄（I/P）

- U5-D1（I, 12-24）：普查工具放 `scripts/layout_census/`，不使用 Rev 17a 保留給 S1、S4 的兩個檔名。
- U5-D2（I, 12-24）：每個條款各自評估，不採「第一個失敗就停」，否則前面的條款會遮住後面的（PITFALLS「operator gate masks every gate behind it」）。
- U5-D3（I, 12-24）：比率按檔案加權；veraPDF 是合成樣板，另列、不混入；少於 3 檔的產生器不給比率。
- U5-D4（I, 12-24）：分組對錯以標籤當答案、分組時不給標籤；無標籤檔只做目視。Rev 17a 未定的細節採用的解讀寫在 `scripts/layout_census/grouping.py` 開頭。
- U5-D5（I, 12-24）：`office-report-23p.pdf` 不是 Rev 17a §2 的參考檔（Astra 跨軌核對發現）。參考檔不在語料內，S7 參考檔驗收維持「未驗」。
- U5-D6（I, 12-24）：選 `FzErrorBase`、ctypes 宣告、view 洩漏上限三個 guard；不新增重播考卷。理由見 `plans/u5-lessons.md` 第 2、3 節。
- U5-D7（I, 12-24）：不改產品碼與共用守衛，以兩份差異檔交付。
- U5-D8（I, 12-24）：整套測試以紀錄模式跑一次，同時當整套驗證與 Windows view 洩漏盤點。紀錄模式不會讓洩漏守衛失敗，因此另查紀錄中 gui、thread、modal 的筆數。
- U5-D9（I, 12-24）：兩份差異檔維持「未接正式線」，由整合者決定何時套用。
- U5-D10（I, 12-24）：業主要求單窗執行，獨立複審代理因配額中斷後不重啟；複審由主 session 對照計畫原文、重算原始紀錄、寫反例完成。這不是第二人複審。
- 業主 U/R/S：本軌沒有需要裁決的項目。
