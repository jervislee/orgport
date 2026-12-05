# OrgPort — Portable 零依賴 Org-mode 任務與筆記管理

OrgPort 是一個純 Python 標準函式庫 + 原生 Web UI 打造的隨身 Org-mode 管理工具。
解壓縮後不需安裝任何套件、不需要網路即可離線執行，所有資料皆以標準 `.org` 純文字儲存在 `data/` 資料夾內。

## 快速啟動

- **Windows**：雙擊 `start.bat`，或執行 `python app.py`
- **macOS / Linux**：執行 `./start.sh`（若無權限可先 `chmod +x start.sh`）或 `python3 app.py`
- **常用啟動參數**：
  - `python app.py --port 9000`（指定連接埠；預設 `8765`，被佔用會自動往後找空埠）
  - `python app.py --data-dir D:\my-org`（指定自訂 `.org` 資料夾）
  - `python app.py --no-browser`（只啟動伺服器，不自動開瀏覽器）

## 功能亮點

1. **真實 `.org` 多檔管理**：支援 `inbox.org`、`projects.org` 等多檔分頁，保留 `#+TITLE:`、`#+TODO:`、`[#A]`、`:tag:`、`:PROPERTIES:`，不污染原檔。
2. **任務狀態循環與排程**：點擊狀態徽章在 `無狀態 → TODO → WAITING → DONE` 間切換（標記 `DONE` 自動紀錄 `CLOSED:`）；點擊日期徽章快速設定 `SCHEDULED` 與 `DEADLINE`。
3. **Agenda 跨檔總覽**：自動彙整已逾期、今日、未來 7 天、等待中與未排程事項（排除 `archive.org`），點擊即可直接跳回原檔案節點。
4. **大綱互動 ↔ 原始 `.org` 雙向切換（`Ctrl+E`）**：支援樹狀折疊、升降級、同層排序，隨時切回純文字編輯。
5. **圖片剪貼簿貼上 / 拖曳與放大檢視**：在筆記編輯區、原始 `.org` 編輯器或 Quick Capture 中按 `Ctrl+V` 貼上截圖或拖曳圖片，自動存至 `data/assets/` 並插入標準 `[[file:assets/...]]` 語法；大綱模式可直接看縮圖並點擊放大。
6. **Quick Capture（`Ctrl+Shift+C`）與跨檔搜尋（`Ctrl+K`）**：快速收件支援直接建立新 `.org` 檔案作為目標。
7. **跨檔移動 / Refile（`m`）與一鍵封存（Archive）**：可將項目連同完整子樹移動至其他 `.org` 檔案頂層、指定標題底下或現場新建的 `.org` 檔；完成項目可一鍵封存至 `data/archive.org`。

## 快捷鍵一覽

| 快捷鍵 | 功能 |
| --- | --- |
| `↑` / `↓` | 在 TODO 項目、Agenda 或左側檔案清單間移動 |
| `→` / `←` | 展開/進入子樹、收折/退回上層或左側檔案清單 |
| `Tab` | 折疊 / 展開目前選中節點 |
| `Shift + Tab` | 全域循環切換折疊狀態 |
| `Alt + ←` / `Alt + →` | 升級 / 降級目前節點（含子樹） |
| `Alt + ↑` / `Alt + ↓` | 同層向上 / 向下移動子樹 |
| `Alt + Enter` | 在下方新增同層待辦 |
| `e` | 編輯選中項目的筆記內容 |
| `s` | 設定選中項目的排程日期（SCHEDULED，`Enter` 套用） |
| `d` | 設定選中項目的截止日期（DEADLINE，`Enter` 套用） |
| `m` | 移動 / Reorg 選中項目（含子樹）至其他檔案或項目 |
| `Ctrl + D` | 刪除選中項目（含子項目） |
| `Ctrl + E` | 切換大綱互動模式與原始 `.org` 編輯模式 |
| `Ctrl + S` | 在原始 `.org` 模式儲存檔案 |
| `Ctrl + K` | 跨檔快速搜尋 |
| `Ctrl + Shift + C` | 開啟 Quick Capture 快速收件 |
| `?` | 顯示快捷鍵速查表 |

## 備份與攜帶

整個 `orgport/` 資料夾（或由外層 `python build_zip.py` 產出的 `dist/orgport-portable.zip`）即包含完整程式、`data/*.org` 與 `data/assets/` 圖片，直接複製、壓縮或放進 Git 即可在任何電腦繼續使用。
