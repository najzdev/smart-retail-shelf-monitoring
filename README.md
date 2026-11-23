# Smart Retail Shelf Monitoring

**NAJZ Dev - Hamza Labbaalli Lab**  
Team: Hamza Labbaalli, Abdelouahed Id-boubrik, Yassine Maarouf, and Imane Idhaddou.

A computer-vision application that uses YOLOv8 to watch a retail shelf through a
camera. It shows a live stock report with low-stock highlighting, and an AI
self-checkout where customers show their items to the camera and pay. It runs on
a laptop or on a Raspberry Pi 5 with its camera module.

| Stock report | Self-checkout |
| --- | --- |
| ![Stock report tab](assets/stock.jpg) | ![Self-checkout tab](assets/checkout.jpg) |

## Features

- Real-time product detection with YOLOv8.
- Live camera input: laptop webcam, USB webcam, or the Raspberry Pi camera module.
  Video files still work for testing.
- **Stock report:** product counts, with low stock shown in orange.
- **Self-checkout:** scan the items in view, correct the cart with +1 / −1,
  pay, and save a dated receipt. Prices are in Moroccan dirhams (MAD).
- People, tables and other non-products are never billed.
- Speed options for small boards: a smaller model input and frame skipping.
- Custom-model training support with Ultralytics.

## Setup (laptop)

Use Python 3.9 or newer. Installing the CPU-only build of PyTorch first avoids
downloading several GB of GPU libraries:

```bash
python -m venv .venv
source .venv/bin/activate
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
```

On Linux, install Tkinter if it is not already available:

```bash
sudo apt install python3-tk
```

## Run the monitor

```bash
python shelf_monitor.py                            # laptop webcam (camera 0)
python shelf_monitor.py --source 1                 # another camera
python shelf_monitor.py --source sample_video.mp4  # a video file
```

The window opens maximised. Use the **Stock Report** and **Self-Checkout** tabs
on the right.

Options:

```text
--source      Camera index (0, 1, ...), "picam" for the Raspberry Pi camera
              module, or a video file (default: 0). --video also works.
--model       YOLO weights file (default: yolov8n.pt)
--threshold   Maximum count considered low stock (default: 3)
--imgsz       Model input size; use 320 on a Raspberry Pi (default: 640)
--skip        Run detection every N frames; use 3 on a Raspberry Pi (default: 1)
--prices      Price list for the self-checkout (default: prices.json)
```

## Raspberry Pi 5

![Raspberry Pi 5](assets/raspberry-pi-5.png)

Tested on a Raspberry Pi 5 with the Camera Module 3, running Raspberry Pi OS
64-bit. Copy the project to the Pi, then from its desktop terminal:

```bash
chmod +x run_pi.sh
./run_pi.sh            # camera module if connected, otherwise USB webcam 0
./run_pi.sh picam      # force the camera module
./run_pi.sh 0          # force a USB webcam
```

The first run installs the system packages, creates a `.venv-pi` environment
with CPU-only PyTorch, and installs the requirements (10–20 minutes). Later runs
start in a few seconds. The script runs the app with `--imgsz 320 --skip 3`.

The camera module is read through `rpicam-vid`, because OpenCV cannot open it
directly on a Pi 5.

Tips:

- Use the official 27 W USB-C power supply. With a weaker charger the Pi shows a
  low-voltage warning, and a laptop USB port is not enough to boot it.
- If the camera shows `Device timeout` errors, reboot the Pi and test it with
  `rpicam-hello -t 10000`.
- The app opens a window, so run it from the Pi's desktop (monitor, VNC or
  Raspberry Pi Connect), not from a plain SSH session.

## Self-checkout prices

`prices.json` holds the currency and a price per detected class:

```json
{
  "currency": "MAD",
  "items": {
    "bottle": 6.0,
    "person": null
  }
}
```

Edit the prices freely. Setting an item to `null` marks it as not for sale.
If the file is missing, it is recreated with the class names of the current
model. Receipts are saved in the `receipts/` folder.

## Train a custom model

The pre-trained model knows general classes (bottle, cup, bowl…), not brands.
To recognise your own products, train on a Roboflow-exported `data.yaml`:

```bash
python train_shelf_model.py --data path/to/data.yaml
```

The best weights are saved under:

```text
runs/detect/shelf_custom/weights/best.pt
```

Use the trained model with:

```bash
python shelf_monitor.py --model runs/detect/shelf_custom/weights/best.pt
```

Delete `prices.json` once so it is recreated with the new class names.

## Verify model weights

```bash
python verify_model.py
```

## Project files

| File | Purpose |
| --- | --- |
| `shelf_monitor.py` | Detection dashboard: stock report and self-checkout |
| `run_pi.sh` | Sets up and starts the app on a Raspberry Pi 5 |
| `prices.json` | Self-checkout price list (MAD) |
| `train_shelf_model.py` | Trains a custom YOLOv8 model |
| `verify_model.py` | Downloads or verifies YOLOv8 nano weights |
| `requirements.txt` | Python dependencies |

## Credits

Created by **NAJZ Dev - Hamza Labbaalli Lab** with **Abdelouahed Id-boubrik,
Yassine Maarouf, and Imane Idhaddou**, supervised by **Prof. Amine Rghioui**
(Faculté des Sciences, Université Ibn Zohr, Agadir).
