# CAN Listener

CAN / CAN-FD 多埠監聽工具，網頁介面。用來在透過 CAN 更新 MCU 韌體時，監聽匯流排上的所有封包，找出偶發失敗的原因。

- 支援硬體：**CANable**（slcan 韌體，含 CANable 2.0 CAN-FD；或 candleLight 韌體）、**PEAK PCAN-USB FD**（以及 PCAN-USB）
- 可同時開啟多個 CAN Port，每個封包標上 **Port#** 與 **timestamp**
- 多個 Port 的封包依時間順序**合併成一個串流**
- 時間可顯示為 **一般時間** 或 **UNIX timestamp**（另有相對時間、與上一筆間隔）
- 匯出 **.csv**（依時間排序，可套用 Port / ID 篩選），且擷取過程會自動存檔到 `logs/`
- 預設 **Listen-only** 模式，監聽器不會 ACK 或送出任何東西，不干擾韌體更新
- 會記錄 **Error Frame**，可勾選「只看錯誤框」
- 內建 **Demo 模擬** 介面，沒有硬體也能試用

## 架構（前後端分離）

```
 ┌──────────── 任何電腦的瀏覽器 ────────────┐        ┌──── 接 CAN 硬體的電腦 ────┐
 │ frontend/  (HTML / JS / CSS，純靜態網頁)  │  HTTP  │ backend/  (Python)        │   USB   ┌──────────────┐
 │  Port 設定、即時封包表、篩選、匯出 CSV    │ ◀────▶ │  aiohttp REST + WebSocket │ ◀─────▶ │ PCAN-USB FD  │
 └───────────────────────────────────────────┘  WS    │  python-can 讀取硬體      │         │ CANable ...  │
                                                       └───────────────────────────┘         └──────────────┘
```

- **後端 `backend/`**：負責存取硬體（PCAN 透過 PEAK 的 PCAN-Basic 驅動、CANable 透過序列埠 / gs_usb）、
  多埠擷取、時間對齊與合併、自動存檔與 CSV 匯出，對外只提供 REST API 與 WebSocket。
- **前端 `frontend/`**：純靜態網頁，所有操作都透過 API 完成。可以由後端直接提供（預設），
  也可以放在任何網頁伺服器上，或直接開啟 `index.html`，再指定要連的後端位址。

瀏覽器本身無法直接驅動 PCAN（PEAK 驅動是原生程式庫，WebUSB / WebSerial 都碰不到），
所以由後端負責硬體，網頁就能從本機或區網內任何一台電腦存取 PCAN / CANable。

```
CAN_Listener/
├─ backend/
│  ├─ can_listener/      後端程式 (python -m can_listener)
│  └─ requirements.txt
├─ frontend/             前端網頁 (index.html, app.js, style.css)
├─ run.bat / run.sh      啟動後端（同時提供前端網頁）
└─ logs/                 自動存檔
```

## 安裝與執行

需要 Python 3.10 以上。第一次執行會自動建立 `.venv` 並安裝套件。

**只在本機使用**（預設只接受本機連線）：

- Windows：雙擊 `run.bat`，瀏覽器會開啟 <http://127.0.0.1:8765/>
- Linux / macOS：`./run.sh`

**讓區網其他電腦用瀏覽器存取**（PCAN 接在這台電腦上）：

```bat
run.bat --host 0.0.0.0 --token 自訂密碼
```

啟動畫面會列出區網網址，例如 `http://192.168.1.20:8765/`，其他電腦用瀏覽器開啟即可，
第一次連線時在「後端」視窗輸入權杖。也可以直接把權杖放在網址上：
`http://192.168.1.20:8765/?token=自訂密碼`。Windows 防火牆若跳出提示，請允許 Python 存取私人網路。

> 開放區網時請務必設定 `--token`，否則同網段任何人都能開始 / 停止擷取與下載紀錄。

**前端與後端分開部署**：把 `frontend/` 放到任何靜態網頁伺服器（或直接開啟 `index.html`），
用 `?server=http://後端IP:8765&token=...` 或畫面上方的「後端：…」按鈕指定後端；後端已啟用 CORS，
可用 `--cors http://前端網址` 限制允許的來源。只要 API 的話加 `--api-only`。

後端參數（也可用環境變數 `CAN_LISTENER_HOST`、`CAN_LISTENER_PORT`、`CAN_LISTENER_TOKEN`、`CAN_LISTENER_CORS`）：

| 參數 | 預設 | 說明 |
|---|---|---|
| `--host` | `127.0.0.1` | `0.0.0.0` 允許區網連線 |
| `--port` | `8765` | HTTP 埠號 |
| `--token` | 無 | 存取權杖 |
| `--cors` | `*` | 允許的前端來源，逗號分隔 |
| `--frontend-dir` | `frontend/` | 前端網頁目錄 |
| `--api-only` | | 不提供前端網頁 |
| `--log-dir` | `logs` | 自動存檔目錄 |
| `--no-browser` | | 不自動開瀏覽器 |

## 後端 API

需要權杖時，請帶 `Authorization: Bearer <token>` 標頭，或 `?token=<token>` 參數（WebSocket 與 CSV 下載用參數）。

| 方法 | 路徑 | 說明 |
|---|---|---|
| GET | `/api/info` | 後端名稱、版本、主機名稱、是否需要權杖（不需權杖） |
| GET | `/api/interfaces` | 支援的介面類型 |
| GET | `/api/devices` | 掃描已連接的 CANable / PCAN |
| GET | `/api/status` | 擷取狀態與各 Port 統計 |
| POST | `/api/start` | `{"channels":[{"port":1,"interface":"pcan","channel":"PCAN_USBBUS1","bitrate":500000,"fd":true,"data_bitrate":2000000,"listen_only":true}],"options":{"ts_source":"aligned","reorder_ms":300}}` |
| POST | `/api/stop` | 停止擷取 |
| POST | `/api/clear` | 清除紀錄 |
| GET | `/api/export.csv` | `?time=unix\|datetime&ports=1,2&ids=7E0,7E8` |
| WS | `/ws` | 推送 `{"type":"frames","rows":[[seq,ts,port,id,flags,dataHex],...]}`、`{"type":"status",...}`、`{"type":"reset"}` |

`flags`：bit0 擴展 ID、bit1 CAN-FD、bit2 BRS、bit3 ESI、bit4 RTR、bit5 Error Frame。

## 硬體設定

| 介面 | 介面選單 | Channel 欄位 | 需要 |
|---|---|---|---|
| CANable (slcan 韌體) | `CANable (slcan 韌體)` | `COM5`、`/dev/ttyACM0` | 無（USB CDC 序列埠） |
| CANable 2.0 FD (slcan) | 同上，勾 CAN-FD | 同上 | Data bitrate 只支援 **2M / 5M** |
| CANable (candleLight 韌體) | `gs_usb` | 裝置索引 `0`、`1`… | `pip install gs_usb pyusb`，Windows 需用 Zadig 裝 WinUSB；僅 CAN 2.0 |
| PCAN-USB FD / PCAN-USB | `PCAN` | `PCAN_USBBUS1`、`PCAN_USBBUS2`… | 安裝 PEAK 驅動（Windows 已含 PCAN-Basic；Linux 需安裝 PCAN-Basic） |
| Linux SocketCAN | `socketcan` | `can0` | 先用 `ip link` 設定 bitrate（candleLight、PCAN 在 Linux 也可走這條） |

「掃描裝置」會列出序列埠與偵測到的 PCAN 通道（★ 表示看起來是 CANable / PCAN），可在 Channel 欄位的下拉清單選用。

PCAN-USB FD 在 CAN-FD 模式下，bit timing 由 80 MHz clock 與取樣點（預設 80%）自動計算。

### 多個 Port

按「＋ 新增 Port」新增一列，每列可選不同硬體，Port# 不可重複。任何一個 Port 開啟失敗不會影響其他 Port，錯誤訊息顯示在「狀態」欄。

## 時間戳與合併

- **硬體時間（對齊到電腦時鐘）**（預設）：保留各介面驅動提供的時間精度（例如 PCAN 硬體 µs 時間戳），
  並自動估算其與電腦時鐘的偏移，使不同 Port 落在同一個時間軸上。
- **電腦接收時間**：直接使用電腦收到封包的時間。

每個 Port 由獨立執行緒讀取，封包先進入「排序緩衝」（預設 300 ms），超過這個時間的封包才依時間順序釋出，
因此即時畫面已是依時間合併的結果；匯出 CSV 時會再對全部封包做一次完整排序。
若有封包晚於緩衝時間才到，畫面上方會顯示「延遲到達」的數量，可把排序緩衝調大。

> slcan 協定本身不帶時間戳（python-can 會以接收時間為準），所以 CANable(slcan) 的時間精度受 USB 序列傳輸影響，約為 ms 等級；
> 需要精確比較不同 Port 之間的先後時，PCAN 的硬體時間戳較可靠。

## CSV 格式

```
No,DateTime,Port,Name,ID,IDE,Type,DLC,Len,Data,HW_Timestamp
1,2026-12-29 17:00:14.552839,1,CAN1,100,STD,CAN,4,4,00 01 00 00,1798563614.552609
2,2026-12-29 17:00:14.552869,1,CAN1,7E0,STD,FD+BRS,15,64,00 00 D1 B5 ...,1798563614.552725
```

- `DateTime` 或 `UNIX_Time`：匯出時選擇
- `Type`：`CAN`、`FD`、`FD+BRS`、`RTR`、`ERR`（error frame）
- `DLC`：DLC 碼；`Len`：資料位元組數
- `HW_Timestamp`：驅動回報的原始時間戳（UNIX 秒）
- 檔案為 UTF-8 with BOM，可直接用 Excel 開啟

自動存檔（`logs/capture_YYYYMMDD_HHMMSS.csv`）在擷取期間即時寫入，同時含 UNIX 與一般時間兩欄，程式異常結束也不會遺失資料。

## 記憶體

伺服器端預設最多保留 3,000,000 筆（可在「最大筆數」調整，超過時捨棄最舊的），瀏覽器端最多顯示最近 1,000,000 筆。
完整紀錄以自動存檔的 CSV 為準。

## 疑難排解

- **`No module named can_listener`**：請確認 `run.bat` 旁邊有 `backend\` 與 `frontend\` 資料夾。
  若是用 ZIP 下載，請解壓縮整個資料夾，不要只複製 `run.bat`。新版 `run.bat` 找不到時會直接顯示提示。
- 套件安裝中斷：刪除 `.venv` 資料夾後重新執行 `run.bat`。
- 其他電腦連不上：確認後端用 `--host 0.0.0.0` 啟動，並檢查 Windows 防火牆是否允許 8765 埠。
- 網頁顯示「需要正確的存取權杖」：按畫面上方「後端：…」輸入與 `--token` 相同的權杖。
