<div align="center">

# 🛒 Smart Retail Shelf Monitoring

**Edge-AI stock monitoring and self-checkout on a Raspberry Pi 5**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![YOLOv8](https://img.shields.io/badge/YOLOv8-Ultralytics-00FFFF?logo=yolo&logoColor=black)](https://docs.ultralytics.com/)
[![OpenCV](https://img.shields.io/badge/OpenCV-4.8%2B-5C3EE8?logo=opencv&logoColor=white)](https://opencv.org/)
[![Flask](https://img.shields.io/badge/Flask-3.x-000000?logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![SQLite](https://img.shields.io/badge/SQLite-history-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![Raspberry Pi 5](https://img.shields.io/badge/Raspberry%20Pi-5-A22846?logo=raspberrypi&logoColor=white)](https://www.raspberrypi.com/products/raspberry-pi-5/)
![Version](https://img.shields.io/badge/version-2.0.0-blue)

**IoT & Network Project · IISE 2026**<br>
Faculté des Sciences, Université Ibn Zohr, Agadir

[Features](#-features) ·
[Quick start](#-quick-start) ·
[Raspberry Pi 5](#-raspberry-pi-5) ·
[Prices](#-prices-pricesjson) ·
[Custom training](#-limits-and-custom-training) ·
[Project files](#-project-structure)

</div>

---

## 📖 Overview

A Raspberry Pi 5 with its camera watches a shelf or a counter. YOLOv8 runs **on the device itself**
(edge AI, no cloud) and powers three things:

| | Module | What it does |
| :---: | --- | --- |
| 📦 | **Live stock report** | What the camera sees, low stock in orange, out of stock in red. |
| 🧾 | **AI self-checkout** | Customers show their items to the camera, review the cart, pay cash (with change) or by card (simulated), and get a numbered receipt. Returns are refunded. |
| 🔐 | **Admin web portal** | From any phone or computer on the same Wi-Fi, behind a password: live view, sales history, stock history, prices, audit log and settings. |

<table>
  <tr>
    <th>📦 Stock report</th>
    <th>🧾 Self-checkout</th>
  </tr>
  <tr>
    <td><img src="assets/stock.jpg" alt="Stock report tab"></td>
    <td><img src="assets/checkout.jpg" alt="Self-checkout tab"></td>
  </tr>
</table>

## 👥 Team

| | |
| --- | --- |
| 🎓 **Supervisors** | Prof. Amine Rghioui · Prof. Abdelilah Et-Talbey |
| 🧑‍💻 **Team** | Hamza Labbaalli · Abdelouahed Idboubrik · Yassine Maarouf · Imane Idhaddou · Nada Redouan |
| 🧪 **Lab** | NAJZ Dev - Hamza Labbaalli Lab |

## 🏗️ How it works

```mermaid
flowchart LR
    CAM["📷 Camera<br/>Pi module · USB webcam · video"] --> YOLO["🧠 YOLOv8<br/>on-device detection"]
    YOLO --> UI["🖥️ Desktop app<br/>Stock · Checkout · History"]
    YOLO --> WEB["🌐 Admin portal<br/>Flask · port 8080"]
    UI <--> DB[("🗄️ SQLite<br/>sales · refunds · stock · audit")]
    WEB <--> DB
```

## ✨ Features

### 🧾 Self-checkout
- **In view now** shows what will be added, with prices, before the customer presses **Add to cart** (or <kbd>Space</kbd>).
- Counts use the median of the last 10 detections, so one bad frame never changes the bill.
- Only items on the menu are billed. Tableware (spoons, forks, tables) and customers'
  own things (phones, bags) are never charged.
- Removing items or clearing a cart needs the **staff PIN** (stops a customer from lowering the bill).
- Cash payment with quick amounts and the change to give back; card payment is simulated.
- Receipts are numbered (`S-000001`...) and saved in the database and as text files.

### ↩️ Returns and refunds
- Select a sale in **History** (or open it in the portal) and press **Return items**.
- Choose how many of each item come back; the money is given back in cash or to the card.
- A refund (`R-000001`...) is linked to its sale, lowers today's revenue, and puts the items back into the book stock.
- You can never return more than was bought.

### 🗄️ History and saving (SQLite, in `data/`)
- Sales, refunds, sold items, stock snapshots every 30 s, and an audit log of every sensitive action.
- Every receipt carries a **SHA-256 hash chained to the previous one**: editing or deleting an old
  sale is detected by **Verify receipts**.
- CSV export of sales and refunds.

### 📊 Book stock vs camera
- In the portal (**Stock**), enter how many units are on the shelf after a delivery.
- Each sale lowers the expected number and each return raises it. When the camera sees fewer
  units than expected, the product is flagged as **missing** (hidden, misplaced or taken without paying).

### 🔐 Admin web portal (port 8080)
- Password login (stored as a salted PBKDF2 hash), lockout after 5 wrong attempts, CSRF-protected forms,
  sessions that expire after 8 hours.
- Live annotated video (streamed only to signed-in admins, never saved), counts, today's sales.
- Sales history with filters and receipt details, 7-day revenue chart, stock history chart.
- Edit names and prices, set stock levels, change the admin password and staff PIN, read the audit log.
- Works offline: no internet or CDN needed.

## 🚀 Quick start

### 1. Install (laptop)

Python 3.10 or newer. Installing the CPU-only build of PyTorch first avoids downloading several GB
of GPU libraries:

```bash
python -m venv .venv
source .venv/bin/activate
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
```

> [!TIP]
> On Linux, install Tkinter if needed: `sudo apt install python3-tk`

### 2. Run

```bash
python shelf_monitor.py                            # laptop webcam (camera 0)
python shelf_monitor.py --source sample_video.mp4  # a video file
```

> [!IMPORTANT]
> On the **first start** the terminal prints a random **admin password** and **staff PIN** once.
> Write them down, or set your own:
>
> ```bash
> python shelf_monitor.py --set-password
> python shelf_monitor.py --set-pin
> ```

### 3. Open the portal

From a phone or computer on the same Wi-Fi: `http://<computer-ip>:8080`
(the address is shown in the app header and in the **About** tab).

<details>
<summary><b>⚙️ All command-line options</b></summary>

```text
--source        Camera index (0, 1...), "picam" for the Raspberry Pi camera module, or a video file
--model         YOLO weights file (default: yolov8n.pt)
--threshold     Count at or below which stock is low (default: 3)
--imgsz         Model input size; 320 on a Raspberry Pi (default: 640)
--skip          Run detection every N frames; 3 on a Raspberry Pi (default: 1)
--prices        Price list (default: prices.json)
--data-dir      Database, receipts, exports and settings (default: data)
--portal-port   Admin portal port (default: 8080)
--no-portal     Do not start the admin portal
--set-password  Set the admin password, then exit
--set-pin       Set the staff PIN, then exit
```

</details>

## 🍓 Raspberry Pi 5

<img src="assets/raspberry-pi-5.png" alt="Raspberry Pi 5" width="420">

Tested on a Raspberry Pi 5 with the Camera Module 3, running Raspberry Pi OS 64-bit.

```bash
git clone https://github.com/najzdev/smart-retail-shelf-monitoring.git
cd smart-retail-shelf-monitoring
chmod +x run_pi.sh
./run_pi.sh            # camera module if connected, otherwise USB webcam 0
```

To update later: `git pull` then `./run_pi.sh` (new Python packages are installed automatically).

- The first run installs everything (10–20 minutes). Later runs start in a few seconds.
- The script runs the app with `--imgsz 320 --skip 3` and prints the portal address.
- The camera module is read through `rpicam-vid`, because OpenCV cannot open it directly on a Pi 5.

> [!WARNING]
> - Use the official 27 W USB-C power supply; a weaker charger causes low-voltage warnings.
> - If the camera shows `Device timeout` errors, reboot and test with `rpicam-hello -t 10000`.
> - Run the app from the Pi's desktop (monitor, VNC or Raspberry Pi Connect), not a plain SSH session.

## 💰 Prices (`prices.json`)

The default list is a café menu, in Moroccan dirhams:

```json
{
  "currency": "MAD",
  "items": {
    "bottle": { "name": "Water / soda", "price": 10.0 },
    "cup": { "name": "Coffee", "price": 12.0 },
    "spoon": null
  }
}
```

`null` means "never billed". Edit the file or use **Prices** in the portal (changes are logged).
If the file is missing, it is recreated from the current model's classes.

## 🎯 Limits and custom training

The pre-trained model knows general classes (bottle, cup, bowl...), not products: it cannot tell
water from soda, or tea from coffee. To recognise your own products, photograph and label them
(for example in Roboflow, with classes like `water`, `soda`, `coffee`), then train:

```bash
python train_shelf_model.py --data path/to/data.yaml
python shelf_monitor.py --model runs/detect/shelf_custom/weights/best.pt
```

Delete `prices.json` once so it is recreated with the new class names, then set the prices.

## 📁 Project structure

| Path | Purpose |
| --- | --- |
| `shelf_monitor.py` | Starts the app |
| `smartretail/app.py` | Command-line options, wiring, first-run secrets |
| `smartretail/ui.py` | Desktop app: stock, checkout, history, refunds, about |
| `smartretail/web.py` + `templates/`, `static/` | Admin web portal |
| `smartretail/store.py` | SQLite: sales, refunds, book stock, snapshots, audit, receipt hash chain |
| `smartretail/checkout.py` | Cart and receipt logic |
| `smartretail/vision.py` | YOLOv8 detection, stable counts, speed measurement |
| `smartretail/camera.py` | Webcams, video files and the Pi camera module |
| `smartretail/catalog.py` | Product names and prices |
| `smartretail/config.py` | Settings and hashed secrets (`data/config.json`) |
| `run_pi.sh` | Sets up and starts the app on a Raspberry Pi 5 |
| `prices.json` | Menu and prices (MAD) |
| `train_shelf_model.py` | Trains a custom YOLOv8 model |
| `verify_model.py` | Downloads or verifies YOLOv8 nano weights |

> [!NOTE]
> The `data/` folder (database, receipts, secrets) is created at run time and is not committed.

---

<div align="center">
<sub>Made with ❤️ for IISE 2026 · Faculté des Sciences, Université Ibn Zohr, Agadir Morocco</sub>
<sub>Made with ❤️ for IISE 2026 · Faculté des Sciences, Université Ibn Zohr, Agadir Morocco</sub>

</div>
