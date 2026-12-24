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

## 開發與測試

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

測試使用合成聊天室名稱及暫存設定，不需要登入 LINE，不讀取實際對話。

## 授權

本專案自製程式碼採 [MIT License](LICENSE)。上游授權聲明另見 `LICENSE-UPSTREAM`。

## 上游

使用 [tingtmu/accessible-LINE](https://github.com/tingtmu/accessible-LINE) 2.8.0，固定 commit `0bdde66e9e2e6169f4a3252194b5762ae638b4d4`。上游 MIT 授權見 [LICENSE-UPSTREAM](LICENSE-UPSTREAM)。本專案不是 LINE 官方產品。
