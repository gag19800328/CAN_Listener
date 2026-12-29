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

## 架構

```
瀏覽器 (HTML/JS)  ⇄  WebSocket / HTTP  ⇄  本機 Python 服務 (aiohttp + python-can)  ⇄  CANable / PCAN
```

PCAN 必須經由 PEAK 的原生驅動（PCAN-Basic）存取，瀏覽器的 WebUSB / WebSerial 無法使用，
所以由本機的 Python 小服務負責讀硬體，網頁負責顯示與操作。服務預設只綁定 `127.0.0.1`。

## 安裝與執行

需要 Python 3.10 以上。

Windows：雙擊 `run.bat`（第一次會建立 `.venv` 並安裝套件），瀏覽器會自動開啟 <http://127.0.0.1:8765/>。

Linux / macOS：

```bash
./run.sh
```

或手動：

```bash
pip install -r requirements.txt
python -m can_listener            # --port 8765 --log-dir logs --no-browser
```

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

- **`No module named can_listener`**：請確認 `run.bat` 旁邊有 `can_listener\` 資料夾（內含 `__main__.py`）。
  若是用 ZIP 下載，請解壓縮整個資料夾，不要只複製 `run.bat`。新版 `run.bat` 找不到時會直接顯示提示。
- 套件安裝中斷：刪除 `.venv` 資料夾後重新執行 `run.bat`。
