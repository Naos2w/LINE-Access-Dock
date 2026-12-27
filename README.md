# LINE Access Dock

Windows 桌面 LINE 的本機 AI 唯讀授權工具。

[English](README.en.md)

## 功能

- 依附 LINE 主視窗的小型 AI 按鈕，按需展開，收合時停止聊天室清單掃描。
- 批次新增／撤銷 AI 讀取授權、單次套用、設定備份及預覽復原。
- 隨 LINE 主視窗顯示，非前景時隱藏；可選 Windows 登入自動啟動監聽器。
- 專用 MCP adapter 只提供 `get_status`、`list_allowed_chats` 和 `read_messages`。

## 安全邊界與限制

這是透過 Windows UI Automation 實作的非官方外掛，不修改 LINE、不注入 DLL、不發送訊息、不自動同步。授權資料及稽核紀錄保存於本機，不包含於 Git。授權依聊天室名稱辨識；同名及變動位置會阻擋，仍請避免授權同名或名稱遭截斷的聊天室。可讀正文僅限使用者已開啟且已授權的聊天室；群組可能需要另開視窗。上游介面更新可能導致相容性問題。已讀狀態不保證所有 LINE 版本均完全不變。

## 下載

由 [GitHub Releases](https://github.com/Naos2w/LINE-Access-Dock/releases) 下載版本 ZIP 與 SHA256SUMS.txt，以 Get-FileHash -Algorithm SHA256 比對雜湊後解壓到專用資料夾。套件不含預先編譯的執行檔，安裝需要 64 位元 Python 3.12、Git 與網路以取得固定版本相依套件。請先閱讀腳本。

## 安裝

需要 Windows x64、LINE Desktop、Python 3.12、Git 及 .NET Framework C# compiler。先 clone 專案，再執行：

```powershell
.\Install.ps1 -AutoStart -StartNow
```

不用自動啟動時省略 `-AutoStart`。已存在不同位置的安裝時，安裝腳本會拒絕覆寫其捷徑。已有正式安裝的使用者請勿直接執行，以免產生兩套本機設定。

首次建立空白 `readonly-config.json`；由使用者手動授權。既有檔案不覆蓋。

## MCP 接入

使用 stdio server，將 MCP client command 指向此 checkout 的 `.venv\Scripts\python.exe`，args 為 `readonly_server.py` 絕對路徑。不要註冊上游原始 server，以免暴露寫入工具。請手動在 client 白名單中只允許上述三項工具，並在使用者明確請求時讀取正文。不會自動修改 MCP client 設定。

## 更新與解除安裝

先執行 `Uninstall.ps1` 停止此 checkout 的 UI／監聽器並移除其捷徑；保留本機授權設定與備份。其後 `git pull --ff-only`，重新執行安裝。若有 MCP client 正使用該 server，也請先停止連線。解除安裝不會刪除 LINE 或對話紀錄，也不刪除本機授權資料。

ZIP 升級：先中斷 MCP 連線、執行舊版 Uninstall.ps1，再驗證新版 ZIP 雜湊並解壓覆蓋原安裝目錄，重新執行 Install.ps1。建議另外備份舊程式與本機授權設定。解除安裝保留虛擬環境、授權設定及備份，不會刪除 LINE 資料。NoShortcuts 專供隔離測試，不允許啟動介面。

## 開發與測試

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

測試使用合成聊天室名稱及暫存設定，不需要登入 LINE，不讀取實際對話。

## 授權

本專案自製程式碼採 [MIT License](LICENSE)。上游授權聲明另見 `LICENSE-UPSTREAM`。

## 上游

使用 [tingtmu/accessible-LINE](https://github.com/tingtmu/accessible-LINE) 2.8.0，固定 commit `0bdde66e9e2e6169f4a3252194b5762ae638b4d4`。上游 MIT 授權見 [LICENSE-UPSTREAM](LICENSE-UPSTREAM)。本專案不是 LINE 官方產品。

### 版本檢查
v0.1.1 起，可在 Dock「編輯」中按「檢查更新」。僅按需連線至公開 GitHub Release，需確認後才下載及升級；不傳送聊天室或設定。若 MCP 尚未中斷、Git 開發目錄、相依套件、Watcher 或封裝清單異動，請使用手動升級。校驗 GitHub Release 的 SHA-256，並在檔案替換失敗時嘗試回復原程式碼；雜湊並非獨立數位簽章。v0.1.0 須先依前述方式手動升級。
## 照片讀取（v0.2.0）

在「編輯 → 照片授權」另行授權已開放文字讀取的聊天室。文字授權設定變更後，照片授權須重新確認。請手動開啟該聊天室（群組需獨立視窗）、保持前景並讓照片完整可見，再要求 AI 列出可見照片、明確同意讀取指定索引。輸出 JPEG MCP 圖片供支援視覺的 AI 辨識；可能包含照片訊息列的少量資訊，並非原始檔。僅在記憶體擷取指定 LINE 視窗及裁切，不開啟聊天室、不捲動、不掃描快取、不同步、不存圖片檔。無法確認範圍時拒絕讀取。photo-permissions.json 不得上傳；v0.1.1 須手動升級。

## 按需捲動搜尋照片（v0.2.1）

使用已開啟、前景且已另外授權照片的聊天室，明確同意讀取照片內容與自動捲動後，可呼叫 scan_photos。由目前畫面往較舊訊息搜尋，每次最多 3 張照片、8 輪捲動（預設 6 輪），不切換聊天室、不移動實體滑鼠、不下載原檔或自動同步。偵測到使用者操作、權限或視窗變更就停止，安全時嘗試還原捲動位置，並回傳 position_restored；不保證完整歷史或絕對復原。原 read_photos 仍不捲動。

搜尋階段與還原階段使用不同時間預算，還原時以可見訊息位置確認（容許 2 像素誤差）。若照片仍是 LINE 灰色佔位圖，以保守影像判斷排除並回報 unavailable_candidates；此計數為候選出現次數而非唯一照片數。無法保證所有佔位圖均被辨識，也不會點開或觸發下載。

每次最多 8 輪搜尋（每輪最多 4 格滾輪），先量測單格位移，在無可完整顯示照片的區段加速，接近目標時減速；回傳實際 wheel_notches。


## 依日期及發送者分批搜尋（v0.3.0）

使用 search_photo_batches，start 提供日期起訖（YYYY-MM-DD，含首尾）及選填精確發送者；continue 僅提供原群組、session_id 與明確內容／捲動同意，直到 more=false（包含還原階段）。每批最多三張；搜尋上限 64 輪、100 張不同擷取影像、最長 366 日日期範圍，閒置 5 分鐘後只能明確取消並嘗試安全還原。請從已授權、已開啟、位於前景的聊天室最新訊息開始，不在批次間操作 Windows 桌面。取消可提前開始位置還原；使用者操作、權限變更、視窗變更或 MCP 中斷皆可能阻止安全復原，不會強制操作。原始位置在多批次完成前保留，不進行背景工作。

日期與發送者僅在 UIA 能可靠判定時比對；缺少發送者、年份不明、未載入或無法完整顯示的相片不會誤列為符合。完全相同擷取影像跨批次略過；感知相似僅標記疑似重複，避免忽略不同施工階段。記憶體僅保留工作階段位置、雜湊及統計指紋，不保存照片檔。結果附日期、發送者與是否達到日期下限，若遇上限、無變化、未知或無法取得的候選，不保證完整。既有 scan_photos 仍單次復原。程式不開聊天室、不標記已讀、不發送、不下載原始照片；LINE 自身前景顯示的已讀行為不受 MCP 控制。

選用逐張預覽：在 start 與每次 continue 同時提供 confirm_preview=true，並指定精確發送者、已獨立開啟的群組視窗。僅點擊可辨識且已確認日期／發送者的縮圖；驗證 LINE 原生預覽視窗及影像與縮圖相符後擷取，立即關閉預覽，不操作未標示日期的媒體時間軸、儲存或下載按鈕。LINE 可能自行載入或快取預覽。先由新至舊掃描，按同一筆已驗證訊息的座標在記憶體拼接畫面，重疊像素必須相符；暫存畫布合計上限 16 MiB，辨識完成即釋放，再沿原路逐張定位及讀取，不需最大化。僅留相簿格座標、縮圖指紋及完成狀態，當前縮圖須與拼接時相符；不確定、部分裁切或不相符的格子不視為已讀取，結果標明 incomplete_messages。只有日期邊界、所有辨識格與位置還原皆核實時才宣告完整。明確加上 allow_thumbnail_fallback=true（start 及每次 continue 一致）可在預覽比對失敗時回傳重新核對的當前縮圖；安全檢查失敗仍停止。每張回傳 quality=preview 或 thumbnail、preview_verified；preview_tiles_read 與 thumbnail_tiles_read 分開統計，coverage_verified 表示格子涵蓋及位置已核實，complete_verified 仍要求全部為已核對的放大預覽。縮圖邊緣變動時，僅在同一已核對格子內比對核心指紋，歧義仍拒絕；預覽未開啟或縮圖暫時不符時最多重試一次，相同預覽畫面不重複比對。不同 LINE 版本與相簿樣式仍可能無法辨識。

### v0.3.1 預覽穩定性改善

辨識原生預覽的標題列及側邊黑邊後，優先比對照片區域；不降低影像相符門檻。Windows / Qt 開啟預覽時若短暫無有效前景視窗或程序 ID，僅在有限時間內重新驗證視窗身分，不強制切換焦點。關閉預覽後等待原群組恢復前景，並持續檢查使用者操作。非目標視窗或權限變更仍停止；預覽並非原始照片，可能仍包含 LINE 介面或遮擋。

### v0.3.2 照片搜尋錯誤診斷

中止時回報固定的原因代碼（reason）及階段（phase），區分使用者操作、授權變更、視窗或介面驗證問題、逾時及未分類錯誤。不傳出原始例外文字或追蹤資訊；中止後不再捲動，位置可能未還原。原有有限次預覽重試與安全限制保持不變。
