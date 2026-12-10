# LINE 家庭群組 AI 動漫風改圖機器人

讓家人在 LINE 家庭群組或私訊中直接上傳照片，幾秒內自動透過 **Google Gemini（Nano Banana 2.1）** 轉成動漫風格並即時回傳成品圖片，不用再切換到第三方 App 跑圖、下載、再手動上傳！

---

## ✨ 設計特色

- **極致隱私休眠設計**：平時（無論群組或私訊）機器人完全處於休眠狀態，**不寫入日誌、不下載檔案、不標示已讀、也不顯示底部狀態按鈕**；只有主動輸入 `!改圖`（支援全形 `！改圖`）後才會短暫喚醒 3 分鐘，改完 1 張照片立即自動切回休眠！
- **無常駐底部按鈕列**：僅在輸入 `!改圖` 或 `!說明` 時短暫顯示畫風按鈕；只要傳完照片或輸入 `!取消`，按鈕立即收起，保持畫面乾淨。
- **7 種熱門畫風 + 一鍵切換按鈕**：
  - `粉彩繪本`（預設，直接輸入 `!改圖` 即套用；或 `!改圖 粉彩繪本`）
  - `日系動漫`（`!改圖 動漫化` / `!改圖 日系動漫`）
  - `吉卜力`（`!改圖 吉卜力`）
  - `Q版公仔`（`!改圖 Q版`）
  - `韓漫風`（`!改圖 韓漫`）
  - `新海誠風`（`!改圖 新海誠`）
  - `3D 動畫`（`!改圖 3D`）
- **支援補充微調要求**：例如輸入 `!改圖 背景改成櫻花` 或 `!改圖 吉卜力 背景改成海邊` 再傳照片，就能額外客製背景。
- **即時標註單張預估花費**：每次回傳成品圖片時，自動依據該次 Gemini API token 用量計算並顯示預估新台幣（NT\$）與美元（US\$）花費（可透過 `.env` 的 `USD_TO_TWD` 調整匯率）。
- **雲端／本機雙棲架構**：內建圖片記憶體暫存端點（`/images/{token}.jpg`），不需額外架設 S3 或圖床；附帶 `Dockerfile` 與 `render.yaml` 可一鍵部署。

---

## 🧭 系統流程

```text
LINE 群組 / 私訊傳圖
       │
       ▼
POST /callback (FastAPI 驗簽 + 背景處理)
       │
       ▼
LineMessagingClient 下載原圖 -> Pillow 修正直拍旋轉與縮放
       │
       ▼
Gemini Interactions API (gemini-nano-banana-2.1) 圖生圖
       │
       ▼
暫存成 JPEG 到 ImageStore (/images/{token}.jpg)
       │
       ▼
LINE reply_message (失敗自動 fallback push_message) 回傳 ImageMessage
```

---

## 🔧 事前準備

### 1. 申請 LINE Messaging API（免費）
1. 前往 [LINE Developers Console](https://developers.line.biz/console/) 登入並建立一個 **Provider**。
2. 在該 Provider 下建立一個 **Messaging API Channel**。
3. 進入 **LINE Official Account Manager**（設定 → 回應設定 & 帳號設定）：
   - **開啟**「允許機器人加入群組或多人聊天室（Allow bot to join group chats）」✅（**非常重要，沒開就拉不進家庭群組**）
   - **開啟**「聊天（Chat）」✅（**不自動已讀關鍵**：關閉聊天時 LINE 會把私訊自動標記為已讀；開啟聊天後，未處理的私訊就會維持未讀狀態）
   - **關閉**「自動回應訊息（Auto-response messages）」❌（避免每次講話都被官方預設罐頭訊息打斷）
   - **開啟**「Webhook（Use webhook）」✅
4. 回到 LINE Developers Console：
   - 在 **Basic settings** 頁籤複製 `Channel secret` → 填入 `LINE_CHANNEL_SECRET`
   - 在 **Messaging API** 頁籤點擊 **Issue** 產生 `Channel access token` → 填入 `LINE_CHANNEL_ACCESS_TOKEN`

### 2. 申請 Google Gemini API Key
1. 前往 [Google AI Studio](https://aistudio.google.com/) 建立 API Key → 填入 `GEMINI_API_KEY`。
2. 預設使用 `gemini-nano-banana-2.1`（`1K` 解析度約 US\$0.034 / 張，約合新台幣 1 元出頭；需在 Google AI Studio / Google Cloud 綁定計費帳號才能使用影像生成模型）。
3. 若想進一步降低成本與加速，可將 `.env` 中的 `GEMINI_IMAGE_MODEL` 改為 `gemini-3.1-flash-lite-image`；想要極致畫質可改為 `gemini-3-pro-image`。

---

## 💻 本機測試指南（Windows PowerShell）

### 1. 建立環境與安裝套件
```powershell
cd line-anime-bot
Copy-Item .env.example .env
# 編輯 .env 填入 LINE_CHANNEL_ACCESS_TOKEN、LINE_CHANNEL_SECRET、GEMINI_API_KEY

.venv\Scripts\python.exe -m pip install -r requirements.txt
```
（若尚未建立 `.venv`，可用 `uv venv .venv; uv pip install --python .venv\Scripts\python.exe -r requirements.txt`）

### 2. 先用本機 CLI 測試一張照片的動漫化效果
不需先開 LINE Webhook，就能先確認 Gemini Key 與畫風效果：
```powershell
.venv\Scripts\python.exe scripts\test_local_convert.py C:\path\to\family.jpg --style ghibli
```
成品會輸出到 `output\family_ghibli.jpg`。

### 3. 啟動本機伺服器並接上 LINE Webhook
1. 啟動 FastAPI：
   ```powershell
   .venv\Scripts\uvicorn.exe src.app:app --host 0.0.0.0 --port 8000
   ```
2. 開另一個終端機用 Cloudflare Tunnel 取得免費 HTTPS 暫時網址（LINE 強制要求 Webhook 與回傳圖片皆須 HTTPS）：
   ```powershell
   cloudflared tunnel --url http://localhost:8000
   ```
3. 將產生的 `https://xxxx.trycloudflare.com` 填入 `.env` 的 `PUBLIC_BASE_URL`（改完重啟 uvicorn），並在 LINE Developers Console 的 **Webhook URL** 填入：
   ```text
   https://xxxx.trycloudflare.com/callback
   ```
   按下 **Verify** 出現 Success 即可開始在手機 LINE 測試！

---

## ☁️ 雲端 24 小時部署（推薦，電腦關機也能用）

### 方案 A：Render（直接支援本專案 `render.yaml`）
1. 將本專案推上你的 GitHub 私人儲存庫。
2. 到 [Render](https://render.com/) 選擇 **New + -> Blueprint**（或 Web Service），連結該儲存庫。
3. 在 Environment Variables 填入：
   - `LINE_CHANNEL_ACCESS_TOKEN`
   - `LINE_CHANNEL_SECRET`
   - `GEMINI_API_KEY`
4. 部署完成後取得 Render 分配的 `https://你的服務.onrender.com`，再將它設進 `PUBLIC_BASE_URL` 與 LINE Console Webhook URL（加上 `/callback`）。
   > 提醒：Render Free 方案閒置 15 分鐘會休眠，家人久久傳一次的第一則訊息可能會等約 20～40 秒喚醒；若想秒回不休眠，可選擇 Render Starter、Zeabur 或 Google Cloud Run。

### 方案 B：Zeabur / Google Cloud Run（Docker 部署）
本專案已附帶 `Dockerfile`，支援 `PORT` 環境變數，可直接選擇 Dockerfile 部署並設定上述三個環境變數即可。

---

## 👨‍👩‍👧‍👦 家庭群組長輩懶人包（可直接複製貼到群組公告）

> 🎨 **家裡專屬的「照片變動漫」機器人來囉！**
>
> **【怎麼用？超簡單 3 步驟】**
> 1️⃣ 需要用時才打字傳送 **`!改圖`** 叫醒它（平時它都休眠不打擾，也不會亂讀照片）
> 2️⃣ 看到機器人回覆「已喚醒」後，點選畫面跳出的畫風按鈕（預設是 **粉彩繪本**，也可點 **日系動漫**、**吉卜力**、**Q版公仔** 等），再把要改的照片傳上來
> 3️⃣ 等幾秒鐘，動漫照片就會自動傳回來囉！畫完它就會自動回休眠狀態（長按圖片即可儲存）
>
> 💡 想要特定背景也可以打：`!改圖 背景改成櫻花` 再傳圖喔！
